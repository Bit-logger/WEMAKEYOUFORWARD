"""Supabase-backed seeker accounts, profiles, resumes, applications and saved jobs."""
import json
import logging
from datetime import datetime, timezone

from flask import g, has_request_context

import cv_files
import encryption as enc
import profile_store
from db import Unavailable, already_exists, delete_login, get_db, service_down

log = logging.getLogger(__name__)

APPLICATION_STATUSES = ["Applied", "Shortlisted", "Interview", "Offer", "Hired", "Rejected"]
RESUME_TEMPLATES = [
    {"id": "modern", "name": "Modern", "blurb": "Bold header with an indigo accent."},
    {"id": "classic", "name": "Classic", "blurb": "Traditional serif layout."},
    {"id": "minimal", "name": "Minimal", "blurb": "Clean, spacious and simple."},
]
PROFILE_SECTIONS = [
    {"key": "basic", "label": "Basic Information", "weight": 25, "icon": "user-round"},
    {"key": "education", "label": "Education Details", "weight": 20, "icon": "graduation-cap"},
    {"key": "skills", "label": "Skills & Interests", "weight": 25, "icon": "sparkles"},
    {"key": "experience", "label": "Work Experience", "weight": 20, "icon": "briefcase"},
    {"key": "additional", "label": "Additional Details", "weight": 10, "icon": "list-plus"},
]
_SEEKER_FIELDS = {"password_hash", "google_sub", "full_name"}
# ------------------------------------------------------------- helpers --
def _now():
    return datetime.now(timezone.utc).isoformat()


def _one(table, **filters):
    """First matching row (decrypted), or None. Raises Unavailable when the database does not answer."""
    try:
        q = get_db().table(table).select("*")
        for key, value in filters.items():
            q = q.eq(key, value)
        rows = q.limit(1).execute().data or []
        return enc.decrypt_row(table, rows[0]) if rows else None
    except Exception as exc:
        log.warning("Supabase query on %s failed: %s", table, exc)
        if service_down(exc):
            raise Unavailable(table) from exc
        return None


def _initials(parts, fallback):
    return ("".join(p[0] for p in parts[:2]) or fallback).upper()


# ------------------------------------------------------------ accounts --
def get_seeker(seeker_id):
    return _one("seekers", id=seeker_id) if seeker_id else None


def get_seeker_by_email(email):
    return _one("seekers", email=(email or "").lower())


def get_seeker_by_google_sub(sub):
    return _one("seekers", google_sub=sub)


def create_seeker(email, full_name="", password_hash=None, google_sub=None, is_demo=False):
    row = get_db().table("seekers").insert(enc.encrypt_row("seekers", {
        "email": email.lower(), "full_name": full_name, "password_hash": password_hash,
        "google_sub": google_sub, "is_demo": bool(is_demo),
    })).execute().data[0]
    seeker_id = row["id"]
    profile_store.create(seeker_id)
    return seeker_id


def update_seeker(seeker_id, **fields):
    values = {k: v for k, v in fields.items() if k in _SEEKER_FIELDS}
    if values:
        get_db().table("seekers").update(enc.encrypt_row("seekers", values)).eq("id", seeker_id).execute()


def touch_login(seeker_id):
    get_db().table("seekers").update({"last_login_at": _now()}).eq("id", seeker_id).execute()


def seeker_display(row):
    name = (row["full_name"] or "").strip() or row["email"].split("@")[0]
    parts = [p for p in name.split() if p]
    return {
        "id": row["id"], "email": row["email"], "full_name": name,
        "first_name": parts[0] if parts else name, "initials": _initials(parts, name[:1]),
    }


def delete_seeker_account(seeker_id):
    try:
        cv_files.delete(seeker_id)          # first: if the file cannot be removed, nothing else is
        db = get_db()
        email = (_one("seekers", id=seeker_id) or {}).get("email")
        for table in ("saved_jobs", "applications", "seeker_resumes", "seeker_profiles"):
            db.table(table).delete().eq("seeker_id", seeker_id).execute()
        db.table("seekers").delete().eq("id", seeker_id).execute()
        delete_login(email)
        return True
    except Exception as exc:
        log.error("Failed to delete seeker %s: %s", seeker_id, exc)
        return False


# ------------------------------------------------------------- profile --
def get_profile(seeker_id):
    try:
        row = profile_store.load([seeker_id]).get(seeker_id)
    except Exception as exc:
        log.warning("get_profile db error for %s: %s", seeker_id, exc)
        row = None
    profile = {**profile_store.empty(seeker_id), **(row or {})}
    profile["no_experience"] = bool(profile.get("no_experience"))
    profile["visible_to_employers"] = is_visible(profile)
    return profile


def is_visible(profile):
    """Employers can find only people who saved this choice themselves. The database column starts as "true" for
    everyone, so it counts only once the preferences form it belongs to has been saved (work rights are required)."""
    return profile.get("visible_to_employers") is True and bool(profile.get("work_rights"))


def save_profile_fields(seeker_id, **fields):
    values = {k: v for k, v in fields.items() if k in profile_store.FIELDS}
    for key in ("no_experience", "visible_to_employers"):
        if key in values:
            values[key] = bool(values[key])
    if values:
        profile_store.save(seeker_id, values)


def profile_completion(seeker, profile):
    done = {
        "basic": bool((seeker["full_name"] or "").strip() and profile["headline"]
                      and profile["phone"] and profile["location"]),
        "education": bool(profile["education"]),
        "skills": len(profile["skills"]) >= 3,
        "experience": bool(profile["experience"]) or profile["no_experience"],
        "additional": bool(profile["work_rights"] and (profile["pref_location"] or profile["pref_job_type"]
                                                       or profile["pref_work_mode"])),
    }
    sections = [{**s, "done": done[s["key"]]} for s in PROFILE_SECTIONS]
    return sum(s["weight"] for s in sections if s["done"]), sections


# -------------------------------------------------------------- resume --
def get_resume(seeker_id):
    return _one("seeker_resumes", seeker_id=seeker_id)


def save_resume(seeker_id, template, summary, target_role=None, content=None):
    """target_role / content None keep the saved ones. False: the content could not be saved (migration_012 is missing)."""
    more = {"target_role": target_role, "content": content and json.dumps(content, ensure_ascii=False)}
    values = enc.encrypt_row("seeker_resumes", {"seeker_id": seeker_id, "template": template, "summary": summary,
                                                "updated_at": _now(), **{k: x for k, x in more.items() if x is not None}})
    complete = True
    while True:
        try:
            get_db().table("seeker_resumes").upsert(values, on_conflict="seeker_id").execute()
            return complete
        except Exception as exc:            # a column is missing until its migration has been run: save everything else
            missing = next((c for c in more if c in values and f"'{c}'" in str(exc)), None)
            if not missing:
                raise
            values.pop(missing)
            complete = complete and not (missing == "content" and content)


def reset_resume(seeker_id):
    """Clear the resume text and delete the saved CV file."""
    try:
        cv_files.delete(seeker_id)
        if get_resume(seeker_id):
            save_resume(seeker_id, "modern", "", content="")
        return True
    except Exception as exc:
        log.error("Failed to reset resume for seeker %s: %s", seeker_id, exc)
        return False


# ------------------------------------------------------ interview plan --
# Stored in the database so it is the same on every server. Until migration_007 has been run it is kept in this
# process's memory, as before.
_plan_memory = {}


def get_interview_plan(seeker_id):
    try:
        rows = get_db().table("seeker_interview_plans").select("plan").eq("seeker_id", seeker_id).limit(1) \
            .execute().data or []
        return rows[0]["plan"] if rows else None
    except Exception as exc:
        log.info("Interview plan table not available (%s)", type(exc).__name__)
        return _plan_memory.get(seeker_id)


def save_interview_plan(seeker_id, plan):
    try:
        get_db().table("seeker_interview_plans").upsert(
            {"seeker_id": seeker_id, "plan": plan, "updated_at": _now()}, on_conflict="seeker_id").execute()
    except Exception as exc:
        log.info("Interview plan table not available (%s)", type(exc).__name__)
        if len(_plan_memory) > 1000:
            _plan_memory.clear()
        _plan_memory[seeker_id] = plan


def resume_requirements(seeker, profile, resume):
    return [
        {"label": "Professional summary (40+ characters)",
         "done": bool(resume and len(resume["summary"]) >= 40), "where": "resume"},
        {"label": "Headline & contact details",
         "done": bool(profile["headline"] and profile["phone"] and profile["location"]), "where": "basic"},
        {"label": "Education or work experience",
         "done": bool(profile["education"] or profile["experience"]), "where": "education"},
        {"label": "At least 3 skills", "done": len(profile["skills"]) >= 3, "where": "skills"},
    ]


def resume_status(seeker, profile, resume):
    if not resume:
        return "Not started"
    return "Completed" if all(r["done"] for r in resume_requirements(seeker, profile, resume)) else "In progress"


# -------------------------------------------------------- applications --
def get_applications(seeker_id):
    rows = get_db().table("applications").select("*").eq("seeker_id", seeker_id) \
        .order("applied_at", desc=True).order("id", desc=True).execute().data or []
    return [enc.decrypt_row("applications", r) for r in rows]


def applied_job_ids(seeker_id):
    rows = get_db().table("applications").select("job_id").eq("seeker_id", seeker_id).execute().data or []
    return {r["job_id"] for r in rows}


def _insert_once(table, values):
    """False when the row is there already: the same button was pressed twice at the same moment."""
    try:
        get_db().table(table).insert(values).execute()
        return True
    except Exception as exc:
        if not already_exists(exc):
            raise
        return False


def add_application(seeker_id, job_id, cover_note="", answers=()):
    apps = get_db().table("applications")
    if apps.select("id").eq("seeker_id", seeker_id).eq("job_id", job_id).limit(1).execute().data:
        return False
    values = {"seeker_id": seeker_id, "job_id": job_id, "cover_note": cover_note}
    if answers:                                         # the column comes with migration_009, like the questions
        values["answers"] = list(answers)
    return _insert_once("applications", enc.encrypt_row("applications", values))


def get_application(seeker_id, application_id):
    return _one("applications", id=application_id, seeker_id=seeker_id)


def remove_application(seeker_id, application_id):
    if not get_application(seeker_id, application_id):
        return False
    get_db().table("applications").delete().eq("id", application_id).eq("seeker_id", seeker_id).execute()
    return True


# ---------------------------------------------------------- saved jobs --
def saved_job_ids(seeker_id):
    """Newest first. Asked once per page: the menu and the page itself both need it."""
    known = g.setdefault("saved_job_ids", {}) if has_request_context() else {}
    if seeker_id not in known:
        known[seeker_id] = _read_saved_job_ids(seeker_id)
    return list(known[seeker_id])


def _read_saved_job_ids(seeker_id):
    rows = get_db().table("saved_jobs").select("job_id").eq("seeker_id", seeker_id) \
        .order("saved_at", desc=True).execute().data or []
    return [r["job_id"] for r in rows]


def toggle_saved(seeker_id, job_id):
    if has_request_context():
        g.pop("saved_job_ids", None)
    if _one("saved_jobs", seeker_id=seeker_id, job_id=job_id):
        get_db().table("saved_jobs").delete().eq("seeker_id", seeker_id).eq("job_id", job_id).execute()
        return False
    _insert_once("saved_jobs", {"seeker_id": seeker_id, "job_id": job_id})
    return True


def format_date(value):
    try:
        d = datetime.strptime(value[:10], "%Y-%m-%d")
        return f"{d.day} {d:%b %Y}"
    except (ValueError, TypeError):
        return value or ""


# ---------------------------------------------------- candidate search --
def display_names(ids):
    """{seeker id: (name, initials)}. Only the name is read, so never password hashes or contact details."""
    try:
        rows = get_db().table("seekers").select("id,full_name").in_("id", ids).execute().data or [] if ids else []
        names = {s["id"]: enc.decrypt_row("seekers", s).get("full_name") or "" for s in rows}
    except Exception:
        names = {}
    out = {}
    for i in ids:
        name = names.get(i, "").strip() or "Job seeker"
        out[i] = (name, _initials(name.split(), "?"))
    return out


def search_candidates(keyword="", location="", limit=12, offset=0):
    """Employer-side candidate search across all countries. Only profiles that opted in (visible_to_employers)
    are returned and no contact details are exposed (email / phone stay private)."""
    import geo
    try:
        rows = profile_store.visible()
    except Exception as exc:
        log.warning("candidate search failed: %s", exc)
        return [], 0

    words = [w for w in (keyword or "").lower().replace(",", " ").split() if w]
    hits = []
    for p in rows:
        if not is_visible(p) or not (p.get("headline") or p["skills"]):
            continue  # empty profiles are not useful to employers
        if location and not geo.location_matches(
                location, (p.get("location") or "") + ", " + (p.get("pref_location") or "")):
            continue
        hay = " ".join([p.get("headline") or "", p.get("location") or "",
                        *[str(s) for s in p["skills"]], *[str(s) for s in p["interests"]]]).lower()
        if words and not all(w in hay for w in words):
            continue
        hits.append(p)

    total = len(hits)
    page = hits[offset:offset + limit]
    if not page:
        return [], total
    ids = [p["seeker_id"] for p in page]
    try:
        roles = profile_store.load(ids)     # with the work experience, which the search itself does not need
    except Exception:
        roles = {}
    names = display_names(ids)

    out = []
    for p in page:
        name, initials = names[p["seeker_id"]]
        out.append({
            "id": p["seeker_id"], "name": name, "initials": initials,
            "headline": p.get("headline") or "", "location": p.get("location") or "",
            "skills": [str(x) for x in p["skills"]][:8], "work_rights": p.get("work_rights") or "",
            "pref_work_mode": p.get("pref_work_mode") or "", "pref_job_type": p.get("pref_job_type") or "",
            "experience_count": len(roles.get(p["seeker_id"], p).get("experience") or []), "no_experience": bool(p.get("no_experience")),
            "updated": (p.get("updated_at") or "")[:10],
        })
    return out, total
