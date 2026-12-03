"""Payment terms, Gmail (sending invoices from the business's Google Workspace mailbox) and Stripe (card payments).

Pure helpers: no database. Every call out goes through TRANSPORT (tests replace it), so no test ever reaches Google or Stripe.
"""
import base64
import hashlib
import hmac
import time
from email.message import EmailMessage
from urllib.parse import urlencode

import httpx

TRANSPORT = None          # tests: a function(method, url, **kwargs) -> object with .status_code, .json(), .text


class BillingError(Exception):
    """A refusal from Google or Stripe, in words the office can act on."""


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
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return err.get("message") or err.get("status") or str(err)[:300]
    return data.get("error_description") or (err if isinstance(err, str) else "") or str(data)[:300]


# ---------------------------------------------------------------- payment terms
TERMS = {
    "50_50": {"label": "50% down, 50% on completion",
              "parts": [("Deposit (50% down)", 0.5, "approval"), ("On completion (50%)", 0.5, "completion")]},
    "33_33_33": {"label": "33% down, 33% at a milestone, 33% on completion",
                 "parts": [("Deposit (33% down)", 1 / 3, "approval"), ("At {milestone} (33%)", 1 / 3, "milestone"),
                           ("On completion (34%)", 1 / 3, "completion")]},
    "finance_6": {"label": "6 months interest-free financing",
                  "parts": [("6 months interest-free financing", 1.0, "approval")]},
    "full_completion": {"label": "Paid in full on completion",
                        "parts": [("Paid in full on completion", 1.0, "completion")]},
}
WHEN_WORDS = {"approval": "Due on approval", "milestone": "Due at {milestone}", "completion": "Due on completion"}


def terms_label(key, milestone=""):
    if key == "33_33_33":
        return f"33% down, 33% at {milestone or 'a milestone'}, 33% on completion"
    return TERMS.get(key, {}).get("label", "")


def schedule(key, total, milestone=""):
    """The installments for these terms: [{label, amount, when}], cents exact (the last one takes what rounding left)."""
    parts = TERMS.get(key, {}).get("parts") or []
    total_cents = int(round((total or 0) * 100))
    rows, used = [], 0
    for index, (label, share, when) in enumerate(parts):
        cents = total_cents - used if index == len(parts) - 1 else int(round(total_cents * share))
        used += cents
        rows.append({"label": label.format(milestone=milestone or "the milestone"), "amount": cents / 100, "when": when,
                     "when_words": WHEN_WORDS[when].format(milestone=milestone or "the milestone")})
    return rows


# ---------------------------------------------------------------- Gmail (Google Workspace)
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GMAIL_SEND = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GOOGLE_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL_SCOPES = "openid email https://www.googleapis.com/auth/gmail.send"      # send only: it never reads the mailbox


def google_authorize_url(client_id, redirect_uri, state):
    return GOOGLE_AUTH + "?" + urlencode({"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
                                         "scope": GMAIL_SCOPES, "access_type": "offline", "prompt": "consent",
                                         "include_granted_scopes": "true", "state": state})


def google_exchange(client_id, client_secret, code, redirect_uri):
    """The sign-in's code -> {refresh_token, access_token, expires_at}."""
    r = _call("POST", GOOGLE_TOKEN, data={"code": code, "client_id": client_id, "client_secret": client_secret,
                                          "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    if r.status_code != 200:
        raise BillingError("Google did not connect: " + _said(r))
    data = r.json()
    if not data.get("refresh_token"):
        raise BillingError("Google did not give a lasting sign-in. Remove this app's access in your Google account and connect again.")
    return {"refresh_token": data["refresh_token"], "access_token": data.get("access_token", ""),
            "expires_at": time.time() + float(data.get("expires_in") or 0) - 60}


def google_access(client_id, client_secret, tokens):
    """A working access token (renewed when it is about to run out). Returns (access_token, tokens)."""
    if tokens.get("access_token") and tokens.get("expires_at", 0) > time.time():
        return tokens["access_token"], tokens
    r = _call("POST", GOOGLE_TOKEN, data={"client_id": client_id, "client_secret": client_secret,
                                          "refresh_token": tokens.get("refresh_token", ""), "grant_type": "refresh_token"})
    if r.status_code != 200:
        raise BillingError("Gmail's sign-in stopped working (" + _said(r) + "). Connect Gmail again in Settings.")
    data = r.json()
    tokens = dict(tokens, access_token=data.get("access_token", ""), expires_at=time.time() + float(data.get("expires_in") or 0) - 60)
    return tokens["access_token"], tokens


def gmail_address(access_token):
    r = _call("GET", GOOGLE_USERINFO, headers={"Authorization": "Bearer " + access_token})
    if r.status_code != 200:
        raise BillingError("Google did not say which mailbox this is: " + _said(r))
    return r.json().get("email", "")


def gmail_send(access_token, sender, sender_name, to, subject, text, html=""):
    """Send one email from the connected mailbox. Returns Gmail's message id."""
    message = EmailMessage()
    message["From"] = f"{sender_name} <{sender}>" if sender_name else sender
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    r = _call("POST", GMAIL_SEND, headers={"Authorization": "Bearer " + access_token}, json={"raw": raw})
    if r.status_code not in (200, 202):
        raise BillingError("Gmail did not send it: " + _said(r))
    return r.json().get("id", "")


# ---------------------------------------------------------------- Stripe
STRIPE_API = "https://api.stripe.com/v1"


def stripe_checkout(secret_key, amount, name, description, success_url, cancel_url, reference, email=""):
    """A Stripe Checkout page for one invoice. Returns {id, url}."""
    form = {"mode": "payment", "success_url": success_url, "cancel_url": cancel_url, "client_reference_id": str(reference),
            "metadata[invoice_id]": str(reference), "payment_intent_data[metadata][invoice_id]": str(reference),
            "line_items[0][quantity]": "1", "line_items[0][price_data][currency]": "usd",
            "line_items[0][price_data][unit_amount]": str(int(round(amount * 100))),
            "line_items[0][price_data][product_data][name]": name[:250]}
    if description:
        form["line_items[0][price_data][product_data][description]"] = description[:500]
    if email:
        form["customer_email"] = email
    r = _call("POST", STRIPE_API + "/checkout/sessions", data=form, auth=(secret_key, ""))
    if r.status_code != 200:
        raise BillingError("Stripe did not open a card payment: " + _said(r))
    data = r.json()
    return {"id": data.get("id", ""), "url": data.get("url", "")}


def stripe_session(secret_key, session_id):
    r = _call("GET", STRIPE_API + "/checkout/sessions/" + session_id, auth=(secret_key, ""))
    if r.status_code != 200:
        raise BillingError("Stripe did not find that payment: " + _said(r))
    return r.json()


def stripe_check(secret_key):
    """Is this key Stripe's? Returns the account's name (or '')."""
    r = _call("GET", STRIPE_API + "/account", auth=(secret_key, ""))
    if r.status_code != 200:
        raise BillingError("Stripe refused the key: " + _said(r))
    data = r.json()
    return ((data.get("settings") or {}).get("dashboard") or {}).get("display_name") or data.get("email") or ""


def stripe_signed(payload, header, secret, tolerance=600):
    """Is this webhook really from Stripe (Stripe-Signature: t=…,v1=…)?"""
    try:
        parts = dict(item.split("=", 1) for item in (header or "").split(",") if "=" in item)
        stamp = int(parts.get("t", "0"))
    except ValueError:
        return False
    if not secret or abs(time.time() - stamp) > tolerance:
        return False
    expected = hmac.new(secret.encode("utf-8"), f"{stamp}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()
    sent = [value for key, value in (item.split("=", 1) for item in header.split(",") if "=" in item) if key == "v1"]
    return any(hmac.compare_digest(expected, value) for value in sent)
