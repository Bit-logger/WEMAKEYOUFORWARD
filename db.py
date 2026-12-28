"""Supabase-only persistence layer. No local SQLite database is created."""
import hashlib
import os
import re
import unicodedata
import zlib
import logging
from functools import lru_cache
from flask import current_app
from supabase import create_client, Client
import encryption as enc

log = logging.getLogger(__name__)

class Unavailable(Exception):
    """The database does not answer. The visitor gets "try again soon" (app.database_down), never "not found"."""


def service_down(exc):
    """True when Supabase could not answer at all, unlike an answer such as "wrong password" or "no such table"."""
    import httpx
    if isinstance(exc, (Unavailable, httpx.TransportError, OSError)):
        return True
    status = getattr(exc, "status", None) or getattr(exc, "code", None)     # login errors / database errors
    if str(status) in ("PGRST000", "PGRST001", "PGRST002", "PGRST003"):     # Supabase itself can't reach the database
        return True
    return getattr(exc, "status", None) == 0 or isinstance(status, int) and (status == 429 or status >= 500)


def already_exists(exc):
    """True when a row with the same unique key is there already, for example after a double click."""
    return getattr(exc, "code", "") == "23505"


def schema_missing(exc):
    """True when the error means "this table / column does not exist yet" (a supabase/migration file was not run)."""
    return getattr(exc, "code", "") in ("PGRST204", "PGRST205", "42P01", "42703")


BRAND_COLOURS = ["#5D4FE0", "#2DD9B8", "#0B1230", "#E0975D"]

@lru_cache(maxsize=1)
def _client_cached(url, key):
    return create_client(url, key)

def get_db() -> Client:
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SECRET_KEY") or "").strip()
    if not url or not key or "YOUR_PROJECT_REF" in url or "REPLACE_WITH" in key:
        raise RuntimeError("Supabase is not configured. Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env")
    return _client_cached(url.rstrip("/"), key)


def get_auth_client():
    """Supabase Auth client using the public/publishable key (never the service key)."""
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = (os.environ.get("SUPABASE_ANON_KEY") or os.environ.get("SUPABASE_PUBLISHABLE_KEY") or "").strip()
    if not url or not key or "YOUR_PROJECT_REF" in url or "REPLACE_WITH" in key:
        raise RuntimeError("Supabase Auth is not configured. Set SUPABASE_URL and SUPABASE_ANON_KEY in .env")
    return create_client(url.rstrip("/"), key)

def init_app(app):
    # Fail fast rather than silently falling back to local storage.
    app.config["DATABASE_BACKEND"] = "supabase"
    app.config["SUPABASE_URL"] = os.environ.get("SUPABASE_URL", "")
    app.config["SUPABASE_CONFIGURED"] = bool(app.config["SUPABASE_URL"] and (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or os.environ.get("SUPABASE_SECRET_KEY")))
    if app.config["SUPABASE_CONFIGURED"]:
        with app.app_context():
            get_db()

def _one(table, **filters):
    try:
        q = get_db().table(table).select("*")
        for k, v in filters.items(): q = q.eq(k, v)
        rows = q.limit(1).execute().data or []
        return enc.decrypt_row(table, rows[0]) if rows else None
    except Exception as exc:
        log.warning("Supabase query on %s failed: %s", table, exc)
        if service_down(exc):
            raise Unavailable(table) from exc       # "no such account" would sign the person out
        return None

def get_employer(employer_id):
    return _one("employers", id=employer_id) if employer_id else None

def get_employer_by_email(email): return _one("employers", email=(email or "").lower())
def get_employer_by_google_sub(sub): return _one("employers", google_sub=sub)

def create_employer(email, password_hash=None, google_sub=None, is_demo=False, onboarding_complete=False):
    row = get_db().table("employers").insert({"email": email.lower(), "password_hash": password_hash, "google_sub": google_sub, "is_demo": bool(is_demo), "onboarding_complete": bool(onboarding_complete)}).execute().data[0]
    return row["id"]

def update_employer(employer_id, **fields):
    allowed = {"password_hash", "google_sub", "onboarding_complete", "last_login_at"}
    values = {k: v for k, v in fields.items() if k in allowed}
    if values: get_db().table("employers").update(values).eq("id", employer_id).execute()

def touch_login(employer_id):
    from datetime import datetime, timezone
    get_db().table("employers").update({"last_login_at": datetime.now(timezone.utc).isoformat()}).eq("id", employer_id).execute()

def end_sessions(email):
    """Sign out every browser that logged in to this account before now. False when that could not be saved."""
    from datetime import datetime, timezone
    now, ok = datetime.now(timezone.utc).isoformat(), True
    for table in ("seekers", "employers"):
        try:
            get_db().table(table).update({"sessions_valid_after": now}).eq("email", (email or "").lower()).execute()
        except Exception as exc:       # column missing until migration_007 has been run
            log.warning("Old sessions of %s not ended (%s). Run migration_007.", table, type(exc).__name__)
            ok = False
    return ok


def delete_login(email):
    """Remove the email and password from Supabase Auth, after the account's own data is gone. One person can be a job
    seeker and an employer with the same login, so it stays while the other account exists. Never raises: the data is
    already deleted. Returns True when no login is left."""
    email = (email or "").strip().lower()
    try:
        for table in ("seekers", "employers"):
            if not email or get_db().table(table).select("id").eq("email", email).limit(1).execute().data:
                return False
        admin, page, size = get_db().auth.admin, 1, 1000
        while True:                     # Supabase has no "find by email"
            users = admin.list_users(page=page, per_page=size)
            for user in users:
                if (user.email or "").lower() == email:
                    admin.delete_user(user.id)
                    return True
            if not users:
                return True
            page += 1
    except Exception as exc:            # never log the address
        log.error("A deleted account's login could not be removed (%s). Remove it in Supabase > Authentication > "
                  "Users.", type(exc).__name__)
        return False


def get_company(employer_id):
    company = _one("companies", employer_id=employer_id)
    if not company: return None
    company["initials"], company["color"] = company_look(company["name"])
    return company

def company_look(name):
    """(initials, colour) of the small logo square shown for a company."""
    words = [w for w in name.split() if w[:1].isalnum()]
    return ("".join(w[0] for w in words[:2]).upper() or "?",
            BRAND_COLOURS[zlib.crc32(name.encode()) % len(BRAND_COLOURS)])

def company_key(name):
    """Company name -> web address part. Names without Latin letters get a short stable code instead."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return slug or "company-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]

def same_name(a, b):
    """Company names that a reader would take for the same one: case, accents, spaces and punctuation do not count.
    Names with the same company_key are always the same: they would share one company page and its reviews."""
    a, b = a or "", b or ""
    if company_key(a).replace("-", "") == company_key(b).replace("-", ""):
        return True
    a, b = ("".join(c for c in unicodedata.normalize("NFKC", x).casefold() if c.isalnum()) or x.strip() for x in (a, b))
    return a == b

def company_name_taken(name, employer_id):
    """True if another employer uses this name: job seekers must be able to trust who posted a job."""
    start = 0
    while True:
        rows = get_db().table("companies").select("employer_id,name").order("employer_id") \
            .range(start, start + 999).execute().data or []
        if any(r["employer_id"] != employer_id and same_name(r["name"], name) for r in rows):
            return True
        if len(rows) < 1000:
            return False
        start += 1000

def save_company(employer_id, c):
    client = get_db()
    payload = enc.encrypt_row("companies", {**c, "employer_id": employer_id, "is_registered": bool(c.get("is_registered", True))})
    client.table("companies").upsert(payload, on_conflict="employer_id").execute()
    client.table("employers").update({"onboarding_complete": True}).eq("id", employer_id).execute()
