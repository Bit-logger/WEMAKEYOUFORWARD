"""Changing the email address of an account.

The address belongs to the login in Supabase Auth, which one person can use as a job seeker and as an employer. Supabase
sends the confirmation links and changes the login when they are opened. Until then the new address waits in new_email
(migration_015). settle() moves the account to it as soon as Supabase uses it.
"""
import json
import logging
import urllib.error
import urllib.parse

import auth_common as ac
import db
import validators as v

log = logging.getLogger(__name__)
TABLES = ("seekers", "employers")
FAILED = "We couldn't change your email address right now. Please try again later."
TAKEN = "Another account already uses this email address."
SEND_LIMIT = "Please wait a few minutes before you ask for another confirmation email."


def available(row):
    return "new_email" in row


def _rows(column, value):
    return {t: db.get_db().table(t).select("id,email,new_email,new_email_user").eq(column, value).execute().data or []
            for t in TABLES}


def start(role, row, new, password):
    """Ask Supabase for the change. Returns the errors by field, {} when the emails are on their way."""
    old, new = row["email"], v.normalise_email(new)
    mine = _rows("email", old)
    check = v.validate_company_email if mine["employers"] else v.validate_new_email
    if problem := check(new):
        return {"new_email": problem}
    if new == old:
        return {"new_email": "This is already your email address."}
    if any(_rows("email", new).values()):
        return {"new_email": TAKEN}
    if ac.is_locked(role, old):
        return {"password": ac.LOCKED}
    try:
        result = db.get_auth_client().auth.sign_in_with_password({"email": old, "password": password})
        user, token = result.user.id, result.session.access_token
    except Exception as exc:
        if ac.service_down(exc):
            return {"form": FAILED}
        ac.record_failure(role, old)
        return {"password": "That is not your password. If you log in with Google, choose a password first: use the "
                            "link under “Login” on this page."}
    back = urllib.parse.urlencode({"redirect_to": ac.external_url(f"{role}.login")})
    try:
        ac._auth_api("PUT", f"user?{back}", {"email": new}, token)
    except urllib.error.HTTPError as exc:
        try:
            code = json.loads(exc.read().decode("utf-8", errors="replace")).get("error_code", "")
        except (ValueError, AttributeError):
            code = ""
        if code in ("email_exists", "user_already_exists"):
            return {"new_email": TAKEN}
        log.error("Email change refused (%s %s)", exc.code, code)
        return {"new_email": "This email address can't be used."} if code.startswith("email_address") else \
            {"form": SEND_LIMIT if exc.code == 429 else FAILED}
    except Exception as exc:
        log.error("Email change failed (%s)", type(exc).__name__)
        return {"form": FAILED}
    for table in TABLES:
        db.get_db().table(table).update({"new_email": new, "new_email_user": user}).eq("email", old).execute()
    return {}


def settle(email, user_id):
    """Supabase knows this person under `email`: give the accounts that wait for this address the new one. The login
    must be the one that asked for the change. Never raises: a login must not fail because of it."""
    try:
        for table, rows in _rows("new_email", email).items():
            for row in rows:
                if user_id and row["new_email_user"] == user_id:
                    db.get_db().table(table).update({"email": email, "new_email": None, "new_email_user": None}) \
                        .eq("id", row["id"]).execute()
    except Exception as exc:
        if not db.schema_missing(exc):
            log.error("New email address not saved (%s)", type(exc).__name__)


def check(row):
    """While a change is waiting: True when it was confirmed in the meantime and the account has its new address."""
    if not row.get("new_email"):
        return False
    try:
        user = db.get_db().auth.admin.get_user_by_id(row["new_email_user"]).user
        if (user.email or "").lower() != row["new_email"]:
            return False
    except Exception as exc:
        log.warning("Waiting email change not checked (%s)", type(exc).__name__)
        return False
    settle(row["new_email"], user.id)
    return True
