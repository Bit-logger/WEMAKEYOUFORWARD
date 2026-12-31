"""The admin's desk: what waits for an answer, and checking job ads one after the other.

A paid job ad goes online by itself (job_store.go_live), so "waiting" is more than the ads an admin holds back:
new ads that nobody has read yet are listed too, until an admin marks them as checked or decides about them.
Only admin_manage.py, app.py and the admin templates use this, after the permission checks.
"""
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

import au_time
import inbox
import job_store
import reviews
import settings_store
from db import get_db, schema_missing

log = logging.getLogger(__name__)

HELD = ("Pending", "Review")                # offline until an admin decides
BY_ADMIN = "1"                              # who read an ad: an admin, or "auto" (admin_auto.py)
NEW_DAYS = 14                               # ads that went online longer ago are not listed as new
MAX_BULK = 50
ACTIONS = {"approve": "Approved", "reject": "Rejected", "review": "Review", "suspend": "Suspended"}
QUEUES = {"waiting": "Waiting for you", "new": "New online, not checked", "stopped": "Rejected or suspended"}
REASONS = ("The salary is missing or not realistic.", "Contact details are in the text. Applicants must apply on JOBFLEX.",
           "The text is too short to understand the job.", "The same job is already online.",
           "The text asks applicants for money.", "The text excludes people by age, sex or origin.")


# ------------------------------------------------------- automatic hints --
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?61|0)[\s-]?[2-478](?:[\s-]?\d){8}(?!\d)")
_LINK = re.compile(r"https?://|www\.|(?:wa|t)\.me/|whatsapp|telegram", re.I)
_MONEY = re.compile(r"\b(?:registration|training|application|processing|joining) fee\b|\bdeposit (?:is )?required\b|"
                    r"\bgift cards?\b|\bcrypto(?:currency)?\b|\bbitcoin\b|\bwestern union\b|\bbank details\b", re.I)
_EXCLUDES = re.compile(r"\b(?:males?|females?|men|women|citizens?|locals?) only\b|\bunder (?:the age of )?\d\d\b|"
                       r"\bage[ds]? (?:between )?\d\d\s?(?:-|to|and)\s?\d\d\b|\byoung (?:male|female|man|woman|lady)\b|"
                       r"\bno (?:foreigners|backpackers|indians|asians)\b", re.I)


def words(job):
    """Everything the employer wrote about the job."""
    return "\n".join([str(job.get("about_role") or ""),
                      *(str(x) for key in ("responsibilities", "requirements", "benefits") for x in job.get(key) or [])])


def hints(job, others):
    """[(serious, sentence)]: what to look at before deciding. They only help to read; nothing is decided by them."""
    text, out = words(job), []
    if _MONEY.search(text):
        out.append((True, "The text mentions a fee, a deposit or an unusual way to pay."))
    if _EXCLUDES.search(text):
        out.append((True, "The text may exclude people by age, sex or origin."))
    if _EMAIL.search(text) or _PHONE.search(text) or _LINK.search(text):
        out.append((True, "The text has contact details or a link. Applicants should apply on JOBFLEX."))
    twin = next((j for j in others if j["id"] != job["id"] and job_store.is_live(j) and j["location"] == job["location"]
                 and (j["title"].lower(), j["company"].lower()) == (job["title"].lower(), job["company"].lower())), None)
    if twin:
        out.append((True, f"The same job is already online: number {twin['id']}."))
    low, high = job["salary_min"], job["salary_max"]
    if not low or not high:
        out.append((False, "There is no salary."))
    elif high > low * 2:
        out.append((False, "The highest salary is more than double the lowest."))
    if len(text) < 200:
        out.append((False, "The text is very short."))
    if job.get("employer_id") and not any(j["id"] != job["id"] and j.get("employer_id") == job["employer_id"]
                                          and j["status"] != "Draft" for j in others):
        out.append((False, "This is the first job ad of this employer."))
    return out


# ------------------------------------------------------------ the queues --
def _checked_key(job):
    """Counts for this text only: after a change by the employer the ad is new again."""
    parts = (*(job.get(k) for k in ("title", "company", "location", "salary_min", "salary_max")), words(job))
    return f"job-checked:{job['id']}:{hashlib.sha256(repr(parts).encode()).hexdigest()[:16]}"


def checked(jobs):
    """{id: who checked it} of the jobs whose present text was checked."""
    keys, found = {_checked_key(j): j["id"] for j in jobs}, {}
    names = sorted(keys)
    for start in range(0, len(names), 100):
        try:
            rows = get_db().table("app_settings").select("key,value").in_("key", names[start:start + 100]).execute().data or []
        except Exception as exc:
            if not schema_missing(exc):
                raise
            rows = []
        found.update({keys[r["key"]]: r["value"] for r in rows})
    return found


def _online_since(job):
    return au_time.parse(job.get("published_at") or job.get("live_from")) or job_store.went_live_at(job)


def waiting_since(job):
    """When the ad came to the admin (or went online)."""
    return _online_since(job) if job_store.is_live(job) else au_time.parse(job.get("updated_at")) or job_store.went_live_at(job)


def queue(which):
    """The job ads of one list, longest waiting first."""
    jobs = [j for j in job_store.all_jobs() if not j.get("is_demo")]
    if which == "waiting":
        rows = [j for j in jobs if j["status"] in HELD]
    elif which == "new":
        since = datetime.now(timezone.utc) - timedelta(days=NEW_DAYS)
        rows = [j for j in jobs if job_store.is_live(j) and _online_since(j) >= since]
        done = checked(rows)
        rows = [j for j in rows if j["id"] not in done]
    else:
        rows = [j for j in jobs if j["status"] in ("Rejected", "Suspended")]
        return sorted(rows, key=waiting_since, reverse=True)
    return sorted(rows, key=waiting_since)


def mark_checked(job):
    """Remember that an admin has read this text. Raises when it was not saved."""
    ok, problem = settings_store.set(_checked_key(job), BY_ADMIN)
    if not ok:
        raise RuntimeError(problem)


def seen(job):
    """mark_checked() after something that is already done: it counts even when this is not saved."""
    try:
        mark_checked(job)
    except Exception as exc:
        log.warning("Job %s not marked as checked (%s)", job["id"], type(exc).__name__)


def moderate(job, action, reason=""):
    """Carry out one decision. Returns (new status, None) or (None, why not)."""
    status = ACTIONS.get(action)
    if not status:
        return None, "Choose what to do with the job."
    if action == "approve" and job["status"] in (job_store.EXPIRED, "Draft"):
        return None, "This job's paid time is over or not paid yet. The employer has to pay for it before it can go live."
    import admin_auto
    before = job["status"]
    admin_auto.admin_decided(job["id"])
    job_store.set_status(job, status)
    if status == "Approved":
        seen(job)
    if status != before:
        inbox.job_moderated(job, status, reason)
    return status, None


# ------------------------------------------------------- what is waiting --
def age(when):
    """'3 hours', '2 days': how long something has been waiting."""
    when = au_time.parse(when)
    if not when:
        return ""
    minutes = max(0, int((datetime.now(timezone.utc) - when).total_seconds() // 60))
    for size, word in ((1440, "day"), (60, "hour"), (1, "minute")):
        if minutes >= size:
            n = minutes // size
            return f"{n} {word}{'' if n == 1 else 's'}"
    return "less than a minute"


def _oldest(rows, column="created_at"):
    return min((str(r[column]) for r in rows if r.get(column)), default=None)


def open_reports():
    return get_db().table("admin_reports").select("id,created_at").eq("status", "Open").order("id").limit(1000).execute().data or []


def _waiting_reviews():
    """New reviews and the replies of companies."""
    table = lambda: get_db().table("company_reviews").select("id,updated_at")     # noqa: E731
    try:
        rows = table().eq("status", reviews.WAITING).order("id").limit(1000).execute().data or []
        return rows + (table().eq("reply_status", reviews.WAITING).order("id").limit(1000).execute().data or [])
    except Exception as exc:
        if not schema_missing(exc):
            raise
        return []


def _refund_requests():
    import admin_records
    try:
        return admin_records._payment_query("asked").limit(1000).execute().data or []
    except Exception as exc:
        if not schema_missing(exc):
            raise
        return []


def _disputes():
    import admin_records
    return admin_records._payment_query("disputed").limit(1000).execute().data or []


# key: (permission, one, many, page, icon, button, column with the date, how to read the rows)
KINDS = {
    "held": ("jobs.moderate", "job ad is offline until you decide", "job ads are offline until you decide",
             "/check-jobs?show=waiting", "clipboard-check", "Decide", None, lambda: queue("waiting")),
    "new": ("jobs.moderate", "new job ad is online and not checked", "new job ads are online and not checked",
            "/check-jobs?show=new", "eye", "Check", None, lambda: queue("new")),
    "disputes": ("payments.view", "payment is disputed: answer in Stripe", "payments are disputed: answer in Stripe",
                 "/payments?show=disputed", "shield-alert", "Open", "updated_at", _disputes),
    "refunds": ("payments.view", "refund request", "refund requests", "/payments?show=asked", "receipt", "Answer",
                "refund_requested_at", _refund_requests),
    "reports": ("jobs.moderate", "report from a job seeker", "reports from job seekers", "/reports", "flag", "Read",
                "created_at", open_reports),
    "reviews": ("reviews.manage", "company review or reply to publish", "company reviews or replies to publish",
                "/reviews", "star", "Read", "updated_at", _waiting_reviews),
}


def waiting(can):
    """Everything this admin can answer: [{key, count, text, url, icon, button, since, failed}], also what is empty."""
    out = []
    for key, (perm, one, many, url, icon, button, column, read) in KINDS.items():
        if not can(perm):
            continue
        row = {"key": key, "url": url, "icon": icon, "button": button, "count": 0, "since": None, "failed": False}
        try:
            rows = read()
            row["count"] = len(rows)
            if rows:
                row["since"] = _oldest(rows, column) if column else waiting_since(rows[0]).isoformat()
        except Exception as exc:                # one broken list must not take the whole admin away
            log.warning("Waiting list %s not readable (%s)", key, type(exc).__name__)
            row["failed"] = True
        row["text"] = one if row["count"] == 1 else many
        out.append(row)
    return out


def badges(can):
    """{name of the menu entry: number} for the sidebar."""
    counts = {r["key"]: r["count"] for r in waiting(can)}
    return {"check": counts.get("held", 0) + counts.get("new", 0), "reports": counts.get("reports", 0),
            "reviews": counts.get("reviews", 0), "payments": counts.get("refunds", 0) + counts.get("disputes", 0)}


def reports_page(which):
    """Reports, newest first, with the present state of the job they are about."""
    rows = get_db().table("admin_reports").select("*").eq("status", "Resolved" if which == "resolved" else "Open") \
        .order("id", desc=True).limit(200).execute().data or []
    for r in rows:
        r["job"] = job_store.get_job(r["job_id"]) if r.get("job_id") else None
    return rows
