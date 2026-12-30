"""Two-step login for job seekers and employers: after the password (or Google), a code from an authenticator app.

The secret is stored encrypted, the recovery codes as hashes (migration_015). Every code works once. Wrong codes lock the
account's second step for everybody, not per address: whoever gets this far already knows the password.
"""
import time

from flask import session

import admin_auth
import admin_crypto
import encryption
import login_throttle
from db import get_db

WAIT = 10 * 60                      # between the password and the code
RECOVERY_CODES = 8
WRONG = "That code is not right, or it was used before. Wait for the next code in your app and try again."
LOCKED = "Too many wrong codes. Try again in 15 minutes."


def available(row):
    return "totp_secret" in row     # migration_015 has been run


def enabled(row):
    """An unreadable secret ("" after decrypting with a wrong key) still counts: the second step is never skipped."""
    return row.get("totp_secret") is not None


# ------------------------------------------------------------ at the login --
def hold(role, account_id):
    """The password was right. Nobody is signed in yet: that takes the code."""
    session.clear()
    session["two_step"] = {"role": role, "id": account_id, "at": time.time()}


def waiting(role):
    """The id of the account whose code is asked for, or None."""
    held = session.get("two_step") or {}
    return held.get("id") if held.get("role") == role and time.time() - held.get("at", 0) < WAIT else None


def _key(role, row):
    return f"two-step|{role}|{row['id']}"


def verify(role, row, code):
    """None when the code of the app, or a recovery code, is right. Otherwise what to tell the visitor."""
    key, table = _key(role, row), get_db().table(f"{role}s")
    if login_throttle.is_locked(key):
        return LOCKED
    step = admin_auth.totp_match(row["totp_secret"], code)
    if step:
        # only a newer code counts, checked by the database: two requests can't both use one code
        if table.update({"totp_last_step": step}).eq("id", row["id"]).lt("totp_last_step", step).execute().data:
            login_throttle.clear(key)
            return None
    elif len(admin_crypto.normalise_code(code)) == 12:
        hashes = row.get("recovery_codes") or []
        used = next((h for h in hashes if admin_crypto.check_recovery_code(h, code)), None)
        if used:
            table.update({"recovery_codes": [h for h in hashes if h != used]}).eq("id", row["id"]).execute()
            login_throttle.clear(key)
            return None
    login_throttle.record_failure(key)
    return WRONG


# ---------------------------------------------------------- in the settings --
def new_secret():
    """The secret that is being set up. It stays the same while the page is reloaded."""
    if "new_totp" not in session:
        session["new_totp"] = encryption.encrypt(admin_auth.new_totp_secret())
    return encryption.decrypt(session["new_totp"])


def turn_on(role, row, code):
    """The recovery codes, shown once, or None when the code is wrong."""
    secret = new_secret()
    step = admin_auth.totp_match(secret, code)
    if not step:
        return None
    codes, hashes = admin_crypto.new_recovery_codes(RECOVERY_CODES)
    get_db().table(f"{role}s").update({"totp_secret": encryption.encrypt(secret), "totp_last_step": step,
                                       "recovery_codes": hashes}).eq("id", row["id"]).execute()
    session.pop("new_totp", None)
    return codes


def turn_off(role, account_id):
    get_db().table(f"{role}s").update({"totp_secret": None, "totp_last_step": 0, "recovery_codes": []}) \
        .eq("id", account_id).execute()
