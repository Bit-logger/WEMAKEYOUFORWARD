"""Signing out ends the sign-in on the server too.

The sign-in lives in a signed cookie, so deleting it in one browser does not stop a copy of it. Every sign-in gets a
random number; signing out writes its SHA-256 to the table ended_sessions (migration_018), and a cookie with that
number is refused by every server within CHECK_SECONDS. Until the table exists, signing out works as before.
"""
import hashlib
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone

from flask import session

from db import get_db, schema_missing

log = logging.getLogger(__name__)
TABLE = "ended_sessions"
CHECK_SECONDS = 30          # how long an answer of the database is used again, per server process
KEEP_DAYS = 8               # one day longer than a cookie lives (PERMANENT_SESSION_LIFETIME)
_ended, _checked = {}, {}   # hash -> when it was ended here / when it was last found valid


def _hash(number):
    return hashlib.sha256(number.encode()).hexdigest()


def start():
    session["sid"] = secrets.token_urlsafe(18)


def end():
    """Sign out: forget the cookie and refuse copies of it."""
    number = session.get("sid")
    session.clear()
    if not isinstance(number, str):
        return                              # signed in before this existed
    key = _hash(number)
    _ended[key] = time.time()
    try:
        get_db().table(TABLE).upsert({"key_hash": key}, on_conflict="key_hash").execute()
        get_db().table(TABLE).delete().lt("ended_at", (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()).execute()
    except Exception as exc:
        log.warning("The sign-out was not stored (%s).%s", type(exc).__name__, " Run supabase/migration_018." if schema_missing(exc) else "")


def is_ended():
    number = session.get("sid")
    if not isinstance(number, str):
        return False
    key, now = _hash(number), time.time()
    if key in _ended:
        return True
    if now - _checked.get(key, 0) < CHECK_SECONDS:
        return False
    try:
        found = get_db().table(TABLE).select("key_hash").eq("key_hash", key).limit(1).execute().data
    except Exception as exc:                # not a reason to sign everybody out
        log.info("Ended sessions could not be read (%s)", type(exc).__name__)
        found = None
    for memory in (_ended, _checked):
        if len(memory) > 20000:
            memory.clear()
    if found:
        _ended[key] = now
        return True
    _checked[key] = now
    return False
