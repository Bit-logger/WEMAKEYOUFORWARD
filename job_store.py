"""Supabase-backed jobs, employer applicant pipeline, admin reports and job orders.

Replaces the old in-memory lists in data.py. Run supabase/migration_002_jobs.sql once in the
Supabase SQL editor before starting the app (fresh installs: supabase/schema.sql has everything).
"""
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from itertools import combinations

from flask import g, has_app_context

import au_time
import auth_common
import company_logo
import cv_files
from db import Unavailable, delete_login, get_company, get_db, logo_url, possible_id, schema_missing
import encryption
import matching
import message_files
import profile_store
import questions

log = logging.getLogger(__name__)

STAGES = ["New", "Shortlisted", "Interview", "Offer", "Hired", "Rejected"]
# Employer pipeline stage -> what the job seeker sees in "My Applications"
STAGE_TO_STATUS = {s: s for s in STAGES} | {"New": "Applied"}
EXPIRED = "Expired"          # shown instead of "Approved" once the time is over; never written to the database
DEMO_COMPANY = "Northlane Digital"   # seeded demo jobs from this company belong to the demo employer

JOB_COLUMNS = ("employer_id", "is_demo", "title", "company", "company_initials", "company_color", "location",
               "type", "mode", "experience", "industry", "salary_min", "salary_max", "tags", "closing_date",
               "featured", "urgent", "status", "views", "about_role", "responsibilities", "requirements",
               "benefits", "about_company", "package", "live_from", "live_until",
               "published_at", "questions", "rejected_at")
PAID_TIME = ("live_from", "live_until")     # columns added by migration_008_admin_control
DEFAULT_DAYS = 30                           # one job post, unless the price the employer chose says otherwise
WAIT_BACK = timedelta(days=2)               # waiting after a rejection costs no paid time, up to this long
RENEW_WINDOW_DAYS = 7                       # an employer can pay for more time in the last week, or after the end


def _now():
    return datetime.now(timezone.utc)


def _parse_ts(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return _now()


def _as_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip().startswith("["):
        import json
        try:
            return json.loads(value)
        except ValueError:
            return []
    return []


# ------------------------------------------------------------------ jobs --
def went_live_at(job):
    """When the job was published; its creation time for jobs published before migration_008."""
    return _parse_ts(job.get("published_at") or job.get("created_at"))


def _closing_day(job):
    """The day applications close, or None. A date from before the current paid time is an old one and does not count."""
    try:
        closing = date.fromisoformat(str(job.get("closing_date"))[:10])
    except ValueError:
        return None
    started = au_time.day(job.get("live_from"))
    return None if started and closing.isoformat() < started else closing


def _ends_at(job):
    """When a published job goes offline: at the end of the paid time, or after the employer's own closing date when
    that is sooner. Sample jobs stay online (None), and so there is no end for a job that is not published."""
    if job.get("status") != "Approved" or job.get("is_demo"):
        return None
    closing, ends = _closing_day(job), []
    if job.get("live_until"):
        ends.append(_parse_ts(job["live_until"]))
    if closing:
        ends.append(_parse_ts(au_time.end_of_day(closing.isoformat())))
    return min(ends) if ends else went_live_at(job) + timedelta(days=DEFAULT_DAYS)


def last_day(job):
    """The last day (in Sydney) a published job is or was online. None when it has no end."""
    ends = job.get("ends_at")
    return (_parse_ts(ends) - timedelta(microseconds=1)).astimezone(au_time.ZONE).date() if ends else None


def _shape(row, counts):
    job = dict(row)
    for key in ("tags", "responsibilities", "requirements", "benefits", "questions"):
        job[key] = _as_list(job.get(key))
    ends = _ends_at(job)
    job["ends_at"] = ends.isoformat() if ends else None
    job["days_left"] = _days_left(ends)
    job["ended"] = job["days_left"] == 0
    if job["ended"]:
        job["status"] = EXPIRED
    job["over"] = job["status"] in (EXPIRED, "Closed")          # takes no applications any more
    job["can_reopen"] = job["status"] == "Closed" and time_left(job)
    job["posted_days_ago"] = max(0, (_now() - went_live_at(job)).days)
    job["applications_count"] = counts.get(job["id"], 0)
    job["views"] = job.get("views") or 0
    job["salary_min"] = int(job.get("salary_min") or 0)
    job["salary_max"] = int(job.get("salary_max") or 0)
    if job.get("live_until") and not _closing_day(job):
        job["closing_date"] = au_time.day(job["live_until"])
    job["closing_date"] = str(job.get("closing_date") or "")
    job["featured"] = bool(job.get("featured"))
    job["urgent"] = bool(job.get("urgent"))
    return job


def _days_left(live_until):
    """Whole days until the end, rounded up (0 = ended). None = no end date."""
    if not live_until:
        return None
    seconds = (_parse_ts(live_until) - _now()).total_seconds()
    return max(0, -(-int(seconds) // 86400)) if seconds > 0 else 0


def time_left(job):
    """The days that were paid for are not over yet, whatever the status is."""
    ends = _ends_at({**job, "status": "Approved"})
    return ends is None or ends > _now()


def is_live(job):
    """Visible to job seekers: approved, and its time is not over (then the status is EXPIRED)."""
    return bool(job) and job.get("status") == "Approved"


def can_pay(job):
    """An employer can pay for a draft, or for more time on an ad that ended or ends within a week."""
    if job.get("status") in ("Draft", EXPIRED):
        return True
    if job.get("status") == "Closed":
        return not time_left(job)
    left = job.get("days_left")
    return is_live(job) and left is not None and left <= RENEW_WINDOW_DAYS


# PostgREST returns at most 1,000 rows per response (Supabase default "Max rows"), silently dropping the rest.
PAGE_ROWS = 1000


def _all_rows(query):
    """Every row of query(), read in pages. query() must build a fresh request with a stable order each time."""
    rows = query().execute().data or []
    last = len(rows)
    while last == PAGE_ROWS:
        page = query().range(len(rows), len(rows) + PAGE_ROWS - 1).execute().data or []
        rows += page
        last = len(page)
    return rows


def _application_counts():
    rows = _all_rows(lambda: get_db().table("applications").select("id,job_id").order("id"))
    return Counter(r["job_id"] for r in rows)


# Process-wide cache of the job board. Every page (home, Find Jobs, dashboards, job details) needs the full job
# list; without this each request re-read every job AND every application row from Supabase, which does not
# survive hundreds of concurrent users. Writes made by this process clear it at once; changes made by other
# workers/servers show up within JOBS_CACHE_SECONDS.
import os as _os
import threading as _threading
import time as _time

_CACHE_TTL = max(0.0, float(_os.environ.get("JOBS_CACHE_SECONDS", "10") or 0))
_CHANGED = -1e9                          # "at" after a write: the cached jobs are out of date
_cache = {"at": _CHANGED, "jobs": None, "failed_at": _CHANGED}
_RETRY_AFTER = 2                         # seconds; during an outage not every visitor waits for the database
_cache_lock = _threading.Lock()


def _company_details():
    """{employer_id: what the company shows about itself}. The job board works without it."""
    try:
        rows = _all_rows(lambda: get_db().table("companies").select("employer_id,name,logo_path,about,website").order("employer_id"))
        return {r["employer_id"]: r for r in rows}
    except Exception as exc:                # columns missing until migration_015 has been run
        log.warning("Company logos not read (%s)", type(exc).__name__)
        return {}


def _with_company(job, companies):
    """Add the company's logo, description and website. Not to an ad that an admin gave another company name."""
    company = companies.get(job.get("employer_id")) or {}
    mine = company.get("name") == job.get("company")
    job["company_logo"] = logo_url(company.get("logo_path")) if mine else ""
    for key in ("about", "website"):
        job[f"company_{key}"] = company.get(key) or "" if mine else ""
    return job


def _load_jobs():
    try:
        rows = _all_rows(lambda: get_db().table("jobs").select("*").order("created_at", desc=True).order("id"))
        if not auth_common.demo_enabled():           # sample jobs are never shown in production
            rows = [r for r in rows if not r.get("is_demo")]
        rows.sort(key=went_live_at, reverse=True)
        counts, companies = _application_counts(), _company_details()
        return [_with_company(_shape(r, counts), companies) for r in rows]
    except Exception as exc:
        if not auth_common.demo_enabled():
            log.error("Supabase jobs table query failed (%s)", exc)
            raise Unavailable("jobs") from exc
        log.warning("Supabase jobs table query failed (%s); falling back to seed jobs.", exc)
        import data
        return data.build_seed_jobs()


def _copy(job):
    out = dict(job)
    for key in ("tags", "responsibilities", "requirements", "benefits", "questions"):
        if isinstance(out.get(key), list):
            out[key] = list(out[key])
    return out


def _shared_jobs():
    """The cached jobs themselves: only add_view may change them. While the database is down visitors keep seeing the
    last jobs that were read, unless something changed since (_invalidate): then Unavailable is raised."""
    def fresh():
        return _cache["jobs"] is not None and _time.monotonic() - _cache["at"] < _CACHE_TTL
    if fresh():
        return _cache["jobs"]
    with _cache_lock:                    # only one thread reloads; the others wait and reuse its result
        if not fresh():
            try:
                if _time.monotonic() - _cache["failed_at"] < _RETRY_AFTER:
                    raise Unavailable("jobs")
                _cache["jobs"] = _load_jobs()
                _cache["at"] = _time.monotonic()
            except Unavailable:
                if _time.monotonic() - _cache["failed_at"] >= _RETRY_AFTER:
                    _cache["failed_at"] = _time.monotonic()
                if _cache["jobs"] is None or _cache["at"] == _CHANGED:
                    raise
        return _cache["jobs"]


def all_jobs():
    """Every job (all statuses), newest first. Read only: all visitors share these jobs, because copying a thousand of
    them for every page was most of the server's work. get_job returns a copy."""
    if has_app_context() and "nx_jobs" in g:
        return g.nx_jobs
    jobs = list(_shared_jobs())
    if has_app_context():
        g.nx_jobs = jobs
    return jobs


def _invalidate():
    if has_app_context():
        g.pop("nx_jobs", None)
    _cache["at"] = _cache["failed_at"] = _CHANGED


def refresh():
    """Read the job board from the database again instead of the short-lived shared copy."""
    _invalidate()


def live_jobs():
    return [j for j in all_jobs() if is_live(j)]


def get_job(job_id):
    try:
        job_id = int(job_id)
    except (TypeError, ValueError):
        return None
    return next((_copy(j) for j in all_jobs() if j["id"] == job_id), None)


def _owns(employer, job):
    if job.get("employer_id") == employer["id"]:
        return True
    return bool(employer.get("is_demo") and job.get("is_demo") and job.get("company") == DEMO_COMPANY)


def jobs_for_employer(employer):
    return [j for j in all_jobs() if _owns(employer, j)]


def _write_job(values, run):
    """run(values); again without the newest columns when a migration file (008, 009 or 018) has not been run yet. A missing
    column must never stop a paid job."""
    newest = [group for group in (("rejected_at",), ("questions",), ("published_at",), PAID_TIME) if set(group) & set(values)]
    for left_out in (sum(some, ()) for n in range(len(newest) + 1) for some in combinations(newest, n)):
        try:
            return run({k: v for k, v in values.items() if k not in left_out})
        except Exception as exc:
            if not schema_missing(exc):
                raise
            error = exc
            log.error("A column of the jobs table is missing - run the supabase/migration_008, 009 and 018 files")
    raise error


def create_job(fields):
    values = {k: v for k, v in fields.items() if k in JOB_COLUMNS}
    row = _write_job(values, lambda vals: get_db().table("jobs").insert(vals).execute().data[0])
    _invalidate()
    return row["id"]


def paid_until(job, days):
    """(live_from, live_until) after buying `days`: time still left on a live ad is kept and added to."""
    now, end = _now(), job.get("live_until") or job.get("ends_at")
    start = _parse_ts(end) if end else now
    return now.isoformat(), (max(now, start) + timedelta(days=days)).isoformat()


# An admin stopped or is still checking these: a payment adds the days, but only the admin puts the ad online.
HELD = ("Pending", "Review", "Rejected", "Suspended")


def go_live(job, days, **fields):
    """Give the ad `days` of online time and publish it (unless an admin is holding it back)."""
    live_from, live_until = paid_until(job, days)
    status, last_day = job["status"] if job["status"] in HELD else "Approved", au_time.day(live_until)
    # The employer's own closing date is kept for a new ad when it is sooner. More time moves it to the new end.
    closing = job.get("closing_date") or ""
    if job["status"] in (EXPIRED, "Approved") or not au_time.day(_now()) < closing < last_day:
        closing = last_day
    if not is_live(job):                      # job alerts look for new ads; more time does not make an ad new
        fields["published_at"] = live_from
    if status == "Approved" and job.get("rejected_at"):
        fields["rejected_at"] = None
    update_job(job["id"], status=status, live_from=live_from, live_until=live_until, closing_date=closing, **fields)
    return status == "Approved"


def paid_end(job):
    """When the paid time is over, or None. It stands still from a rejection until the approval, for WAIT_BACK at most."""
    end, rejected = au_time.parse(job.get("live_until")), au_time.parse(job.get("rejected_at"))
    return end + min(_now() - rejected, WAIT_BACK) if end and rejected else end


def after_rejection(job, status):
    """What an admin's decision changes besides the status: the time of a rejection is kept, and the approval after it
    gives the waiting time back."""
    if status == "Rejected":
        return {} if job.get("rejected_at") else {"rejected_at": _now().isoformat()}
    if status != "Approved" or not job.get("rejected_at"):
        return {}
    values, end = {"rejected_at": None}, paid_end(job)
    if end and end > _now():
        values["live_until"] = end.isoformat()
        if job.get("closing_date") == au_time.day(job["live_until"]):       # not a sooner date the employer chose
            values["closing_date"] = au_time.day(end)
    return values


def set_status(job, status):
    """Admin decision. An ad that is put online without any time left gets the default number of days."""
    values = {"status": status, **after_rejection(job, status)}
    if status == "Approved" and not is_live(job):
        end = paid_end(job)
        if not job.get("is_demo") and not (end and end > _now()):
            values["live_from"], values["live_until"] = paid_until({}, DEFAULT_DAYS)
        values["published_at"] = job.get("published_at") or _now().isoformat()
    update_job(job["id"], **values)


def decide_unchanged(job, status):
    """A decision by automation (admin_auto.py). False when anyone changed the ad since it was read: then nothing happens.
    The paid time stands still while an ad waits for the admin, as after a rejection."""
    values = {"status": status, **after_rejection(job, "Approved" if status == "Approved" else "Rejected"),
              "updated_at": _now().isoformat()}
    if status == "Approved":
        values["published_at"] = job.get("published_at") or _now().isoformat()
    rows = _write_job(values, lambda vals: get_db().table("jobs").update(vals).eq("id", job["id"])
                      .eq("status", job["status"]).eq("updated_at", job["updated_at"]).execute().data)
    _invalidate()
    return bool(rows)


def update_job(job_id, **fields):
    values = {k: v for k, v in fields.items() if k in JOB_COLUMNS}
    if values:
        values["updated_at"] = _now().isoformat()
        _write_job(values, lambda vals: get_db().table("jobs").update(vals).eq("id", job_id).execute())
        _invalidate()


POSTED = ("Approved", EXPIRED, "Closed")
EDITABLE = ("Draft", "Rejected", *POSTED)
# One payment is for one job: on a posted ad these stay, so that it can't be turned into another job.
POSTED_FIXED = ("title", "company", "company_initials", "company_color", "location", "industry", "about_company")


def set_open(employer, job_id, is_open):
    """The employer closes their live ad (the job is filled), or opens it again while paid time is left. The paid time
    goes on while it is closed. True when it changed, None when it is not their job."""
    job = get_job(job_id)
    if not job or job.get("employer_id") != employer["id"]:
        return None
    if is_open and not job["can_reopen"]:
        return False
    old, new = ("Closed", "Approved") if is_open else ("Approved", "Closed")
    rows = get_db().table("jobs").update({"status": new, "updated_at": _now().isoformat()}).eq("id", job["id"]) \
        .eq("employer_id", employer["id"]).eq("status", old).execute().data
    _invalidate()
    return bool(rows)


def own_editable(employer, job_id):
    """This employer's job when they may change it: a draft, a posted ad, or one that an admin rejected and that they
    can correct and send again. Not while an admin is checking it or has suspended it."""
    job = own_job(employer, job_id)
    return job if job and job["status"] in EDITABLE else None


def own_job(employer, job_id):
    job = get_job(job_id)
    return job if job and job.get("employer_id") == employer["id"] else None


def is_paid(job):
    """Paid time is left."""
    end = paid_end(job)
    return bool(end and end > _now())


def form_values(job):
    """A stored job with the field names of the post-a-job form."""
    out = {k: job[k] for k in ("id", "title", "location", "type", "mode", "experience", "industry", "salary_min",
                               "salary_max", "closing_date", "responsibilities", "requirements", "benefits", "questions")}
    return {**out, "description": job["about_role"], "skills": job["tags"]}


def save_edit(employer, job, row):
    """Replace the contents of a job (own_editable). Returns its new status, or None when it was paid for, decided on or
    deleted in the meantime. A posted ad keeps its status and its paid time. A rejected ad with paid time left goes back to
    the admin, who alone can put it online. Without paid time it becomes a draft again: it has to be paid."""
    fixed = ("status", "views", "package", "featured", "urgent")
    before = "Approved" if job["status"] == EXPIRED else job["status"]          # as it is in the database
    if job["status"] in POSTED:
        status, fixed = before, fixed + POSTED_FIXED
        last = au_time.day(job.get("live_until"))
        if last and (row.get("closing_date") or "") > last:
            row = {**row, "closing_date": None}                                 # the paid days decide
    else:
        status = "Draft" if before == "Draft" or not is_paid(job) else "Pending"
    values = {**{k: x for k, x in row.items() if k not in fixed}, "status": status, "updated_at": _now().isoformat()}
    rows = _write_job(values, lambda vals: get_db().table("jobs").update(vals).eq("id", job["id"])
                      .eq("employer_id", employer["id"]).eq("status", before).execute().data)
    _invalidate()
    return status if rows else None


ANSWERED = ("Hired", "Rejected")


def _open_applications(job_ids):
    """Applications of people who are still waiting for an answer. Read before the jobs are deleted."""
    if not job_ids:
        return []
    rows = _all_rows(lambda: get_db().table("applications").select("id,job_id,seeker_id,status")
                     .in_("job_id", job_ids).order("id"))
    return [r for r in rows if r["status"] not in ANSWERED]


def _tell_applicants(jobs, applications):
    import inbox
    if applications:
        auth_common.in_background(inbox.jobs_deleted, {j["id"]: j for j in jobs}, applications)


def rename_company(employer_id, old, company):
    """Put the new company name on the ads this employer already has. Ads an admin gave another name keep it."""
    get_db().table("jobs").update({"company": company["name"], "company_initials": company["initials"],
                                   "company_color": company["color"], "updated_at": _now().isoformat()}) \
        .eq("employer_id", employer_id).eq("company", old).execute()
    _invalidate()


def _close_payment_pages(employer_id, job_ids=None):
    import payments
    if employer_id:
        payments.close_pages(employer_id, job_ids)


def delete_job(job_id, employer=None, actor=None):
    """Permanently delete a job with its applications and saved entries. Its orders and payments stay (without the
    job): they are the employer's billing history. If employer is provided, verifies ownership."""
    job = get_job(job_id)
    if not job:
        return False, "Job not found."
    if employer and not _owns(employer, job):
        return False, "You do not have permission to delete this job."
    try:
        applicants, files = _open_applications([job_id]), _files_of([job_id])
        _close_payment_pages(job.get("employer_id"), [job_id])
        get_db().table("jobs").delete().eq("id", job_id).execute()      # with its applications and saved entries
        _invalidate()
        if actor:
            log_deletion("job", job_id, actor, employer["id"] if employer else None, f"{job['title']}, {job['company']}")
        _tell_applicants([job], applicants)
        message_files.remove(files)
        return True, "Job deleted successfully."
    except Exception as exc:
        log.error("Failed to delete job %s: %s", job_id, exc)
        return False, "Could not delete the job. Please try again."


def _files_of(job_ids):
    """Files sent in the conversations about these jobs."""
    rows = []
    for start in range(0, len(job_ids), 200):
        ids = job_ids[start:start + 200]
        rows += _all_rows(lambda: get_db().table("applications").select("id").in_("job_id", ids).order("id"))
    return message_files.paths(r["id"] for r in rows)


def draft_row(employer, company, job):
    """Database row of a new unpaid job, from fields already checked by excel_service.normalize_job."""
    import data
    return {
        "employer_id": employer["id"],
        "is_demo": False,
        "title": job["title"],
        "company": company["name"],
        "company_initials": company.get("initials") or company["name"][:2].upper(),
        "company_color": company.get("color") or "#5D4FE0",
        "location": job["location"],
        "type": job["type"],
        "mode": job["mode"],
        "experience": job["experience"],
        "industry": job["industry"],
        "salary_min": job["salary_min"],
        "salary_max": job["salary_max"],
        "tags": job["skills"] or [job["industry"]],
        "closing_date": job["closing_date"],
        "featured": False,
        "urgent": False,
        "status": "Draft",
        "package": data.STANDARD_PACKAGE["id"],
        "views": 0,
        "about_role": job["description"],
        "responsibilities": job["responsibilities"],
        "requirements": job["requirements"],
        "benefits": job["benefits"],
        "about_company": "",
    }


def bulk_create_jobs(employer, company, jobs_list):
    """Insert reviewed bulk-upload jobs for an employer.

    Every job is validated again here (the browser copy is never trusted). Jobs are created as Draft and only go
    live after payment (payments.api_bulk_checkout / payments.fulfill). Unpaid drafts with the same title from an
    earlier, abandoned upload are replaced instead of being reported as duplicates.
    """
    import data
    import excel_service

    if not isinstance(jobs_list, list) or not jobs_list:
        return {"ok": False, "error": "No jobs provided.", "created_count": 0}
    if len(jobs_list) > data.MAX_BULK_JOBS:
        return {"ok": False, "error": f"Upload at most {data.MAX_BULK_JOBS} jobs at a time.", "created_count": 0}

    mine = jobs_for_employer(employer)
    live_titles = {j["title"].strip().lower() for j in mine if j["status"] not in ("Draft", EXPIRED, "Closed")}
    old_drafts = {j["title"].strip().lower(): j["id"] for j in mine
                  if j["status"] == "Draft" and j.get("employer_id") == employer["id"]}
    to_insert, skipped, invalid, seen, replace_ids = [], [], [], set(), []

    for position, raw in enumerate(jobs_list, start=1):
        job, issues = excel_service.normalize_job(raw)
        title = job["title"]
        if issues:
            invalid.append({"index": position, "title": title or "Untitled", "issues": issues})
            continue
        key = title.lower()
        if key in live_titles:
            skipped.append({"title": title, "reason": "A job with this title is already live or in review."})
            continue
        if key in seen:
            skipped.append({"title": title, "reason": "Duplicate title in this upload."})
            continue
        seen.add(key)
        if key in old_drafts:
            replace_ids.append(old_drafts[key])
        to_insert.append(draft_row(employer, company, job))

    if invalid:
        return {"ok": False, "error": f"{len(invalid)} job(s) still have missing or invalid fields. Fix them and try again.",
                "invalid": invalid, "created_count": 0}
    if not to_insert:
        return {"ok": False, "error": "All jobs were duplicates of jobs you already have live.",
                "created_count": 0, "skipped_count": len(skipped), "skipped": skipped}
    if full := cart_full(employer, len(to_insert) - len(replace_ids)):
        return {"ok": False, "error": full, "created_count": 0}
    try:
        if replace_ids:
            _close_payment_pages(employer["id"], replace_ids)
        res = get_db().table("jobs").insert(to_insert).execute()
        for old_id in replace_ids:          # unpaid drafts from an abandoned upload; only once the new ones are stored
            get_db().table("jobs").delete().eq("id", old_id).eq("employer_id", employer["id"]).eq("status", "Draft").execute()
        _invalidate()
    except Exception as exc:
        log.error("Bulk job insert failed (%s)", type(exc).__name__)
        return {"ok": False, "error": "Could not save the jobs. Please try again.", "created_count": 0}
    created = res.data or []
    return {
        "ok": True,
        "created_count": len(created),
        "created_ids": [r["id"] for r in created],
        "skipped_count": len(skipped),
        "skipped": skipped,
    }


def colleagues(employer_id=None):
    """Employer accounts that belong to somebody else's company (team.py), of one company or of all of them."""
    def query():
        rows = get_db().table("employers").select("id,email,owner_id,created_at,last_login_at,email_notifications")
        return (rows.eq("owner_id", employer_id) if employer_id else rows.gte("owner_id", 1)).order("id")
    try:
        return _all_rows(query)
    except Exception as exc:
        if not schema_missing(exc):
            raise
        return []                           # until migration_015 has been run


def delete_employer_account(employer_id):
    """Permanently delete an employer, their company, jobs, and applications."""
    try:
        email = (get_db().table("employers").select("email").eq("id", employer_id).limit(1).execute().data or [{}])[0].get("email")
        jobs = _all_rows(lambda: get_db().table("jobs").select("id,title,company").eq("employer_id", employer_id).order("id"))
        job_ids = [j["id"] for j in jobs]
        applicants, files = _open_applications(job_ids), _files_of(job_ids)
        logo, team = (get_company(employer_id) or {}).get("logo_path"), colleagues(employer_id)
        _close_payment_pages(employer_id)
        # The company, its colleagues' accounts, jobs, applications and notices go with it, all or nothing (ON DELETE CASCADE).
        # The payments and orders stay, without the account: they are JOBFLEX's own accounts.
        get_db().table("employers").delete().eq("id", employer_id).execute()
        for address in [email, *(c["email"] for c in team)]:
            delete_login(address)
        company_logo.remove(logo)
        _invalidate()
        _tell_applicants(jobs, applicants)
        message_files.remove(files)
        return True, "Employer account deleted."
    except Exception as exc:
        log.error("Failed to delete employer %s: %s", employer_id, exc)
        return False, "Could not delete the account. Please try again."


def admin_delete_user(user_type, user_id):
    """Admin tool to delete any seeker or employer account."""
    if user_type == "seeker":
        import seeker_store
        ok = seeker_store.delete_seeker_account(user_id)
        return ok, "Seeker deleted" if ok else "Failed to delete seeker"
    elif user_type == "employer":
        return delete_employer_account(user_id)
    return False, "Unknown user type"


def add_view(job_id):
    job = get_job(job_id)
    if job:
        shared = next((j for j in (_cache["jobs"] or []) if j.get("id") == job["id"]), None)
        with _cache_lock:                # keep the cached count in step so cached reads don't lose views
            base = max(job.get("views") or 0, (shared or {}).get("views") or 0)
            job["views"] = base + 1
            if shared is not None:
                shared["views"] = job["views"]
        try:
            get_db().table("jobs").update({"views": job["views"]}).eq("id", job["id"]).execute()
        except Exception:
            pass


def unpaid(employer):
    """The cart: jobs this employer wrote but has not paid for."""
    return [j for j in all_jobs() if j.get("employer_id") == employer["id"] and j["status"] == "Draft"]


def cart_full(employer, adding=1):
    """Why these jobs can't be written now, or None. Nobody needs hundreds of unpaid jobs; a script would write them."""
    import data
    if len(unpaid(employer)) + adding > data.MAX_DRAFTS:
        return f"Your cart can hold {data.MAX_DRAFTS} unpaid jobs. Publish or delete some first."


def cart_count(employer):
    """For the top bar of every page, so it must not stop a page when the jobs can't be read."""
    try:
        return len(unpaid(employer))
    except Unavailable:
        return 0


def latest_draft(employer):
    return next(iter(unpaid(employer)), None)


# ------------------------------------------------- employer applicants --
class ApplicantsUnavailable(Unavailable):
    """The applicants could not be read. Never show this as "nobody applied"."""
    message = "Your applicants can't be loaded right now. Please try again."


def candidates_for_employer(employer):
    try:
        return _candidates(employer)
    except Exception as exc:
        log.error("Applicants could not be read (%s)", type(exc).__name__)
        raise ApplicantsUnavailable from exc


def _candidates(employer):
    """Real applications to this employer's jobs, shaped for the applicant board. What the person has not filled in
    stays empty: the values of the job are never shown as if they were the applicant's."""
    my_jobs = {j["id"]: j for j in jobs_for_employer(employer)}
    if not my_jobs:
        return []
    apps = [encryption.decrypt_row("applications", a) for a in _all_rows(
        lambda: get_db().table("applications").select("*").in_("job_id", list(my_jobs))
        .order("applied_at", desc=True).order("id"))]
    seeker_ids = list({a["seeker_id"] for a in apps})
    seekers, profiles = {}, {}
    for start in range(0, len(seeker_ids), 200):      # ids travel in the URL, so ask in short batches
        ids = seeker_ids[start:start + 200]
        for r in get_db().table("seekers").select("id,email,full_name").in_("id", ids).execute().data or []:
            seekers[r["id"]] = encryption.decrypt_row("seekers", r)
        profiles.update(profile_store.load(ids))
    with_cv = cv_files.owners(seeker_ids)
    out = []
    for a in apps:
        job, person, prof = my_jobs[a["job_id"]], seekers.get(a["seeker_id"], {}), profiles.get(a["seeker_id"], {})
        name = (person.get("full_name") or "").strip() or (person.get("email") or "Candidate").split("@")[0]
        skills = _as_list(prof.get("skills"))
        exp_rows = _as_list(prof.get("experience"))
        out.append({
            "id": a["id"],
            "job_id": job["id"],
            "job_title": job["title"],
            "name": name,
            "email": person.get("email", ""),
            "title": prof.get("headline") or "",
            "location": prof.get("location", ""),
            "experience": f"{len(exp_rows)} role{'s' if len(exp_rows) != 1 else ''} listed" if exp_rows
                          else ("No experience yet" if prof.get("no_experience") else ""),
            "skills": skills[:6],
            "applied_date": au_time.day(a.get("applied_at")),
            "stage": a.get("stage") or "New",
            "cover_note": a.get("cover_note", ""),
            "answers": a.get("answers") or [],
            "wanted": questions.wanted(a.get("answers") or []),
            "interview_at": a.get("interview_at") or "",
            "interview_details": a.get("interview_details") or "",
            "feedback": a.get("feedback") or "",
            "note": a.get("employer_note") or "",
            "history": [{k: r.get(k) or "" for k in ("title", "company", "start", "end")} for r in exp_rows],
            "education": [{k: r.get(k) or "" for k in ("qualification", "institution", "year")}
                          for r in _as_list(prof.get("education"))],
            "has_cv": a["seeker_id"] in with_cv,
            "match": matching.score_job(job, prof)[0] if prof else 0,
            "avatar_initials": "".join(p[0] for p in name.split()[:2]).upper() or "?",
        })
    return out


def applicant_for_employer(employer, application_id):
    """The application row if it belongs to one of this employer's jobs, else None."""
    if not possible_id(application_id):
        return None
    rows = get_db().table("applications").select("*").eq("id", application_id).limit(1).execute().data or []
    job = get_job(rows[0]["job_id"]) if rows else None
    return rows[0] if job and _owns(employer, job) else None


def find_applicants(candidates, words="", job_id=None, stage=""):
    """The applicants whose name, email, headline, place, skills or job contain every word that was typed."""
    words = str(words or "").lower().split()
    def fits(c):
        text = " ".join([c["name"], c["email"], c["title"], c["location"], c["job_title"], *map(str, c["skills"])]).lower()
        return all(w in text for w in words)
    return [c for c in candidates if (not job_id or c["job_id"] == job_id) and (not stage or c["stage"] == stage) and fits(c)]


def save_note(employer, application_id, note):
    """The employer's private note. False when the application is not theirs."""
    if not applicant_for_employer(employer, application_id):
        return False
    get_db().table("applications").update(encryption.encrypt_row("applications", {"employer_note": note})) \
        .eq("id", application_id).execute()
    return True


def move_stage(employer, application_id, new_stage, **details):
    """Move an applicant. details: interview_at and interview_details, or feedback (columns from migration_008).
    Returns the application as it was before, or None if it is not this employer's."""
    before = applicant_for_employer(employer, application_id) if new_stage in STAGES else None
    if not before:
        return None
    values = {"stage": new_stage, "status": STAGE_TO_STATUS[new_stage], "updated_at": _now().isoformat()}
    query = get_db().table("applications")
    try:
        query.update(encryption.encrypt_row("applications", {**values, **details})).eq("id", application_id).execute()
    except Exception:
        if any(details.values()) or not details:        # never drop a date or feedback the employer typed
            raise
        get_db().table("applications").update(values).eq("id", application_id).execute()
    return encryption.decrypt_row("applications", before)


# --------------------------------------------------------------- orders --
def record_order(employer_id, job_id, package, payment_session=None):
    """One line per paid job: what the invoice shows, also when the job or the price is changed or deleted later.
    payment_session: the Stripe session that paid for it, so that the invoice can show a refund."""
    row = {"employer_id": employer_id, "job_id": job_id, "package": package["id"], "amount": package["price"]}
    linked = {**row, "days": package.get("days"), "payment_session": payment_session}
    full = {**linked, "job_title": (get_job(job_id) or {}).get("title")}
    for values in (full, linked, row):              # fewer columns until migration_018 / migration_013 have been run
        try:
            return get_db().table("job_orders").insert(values).execute()
        except Exception as exc:
            if not schema_missing(exc) or values is row:
                raise
            log.error("Order saved without all its details - run supabase/migration_013 and migration_018")


def refund_orders(session_id, back, total):
    """Share a refund of `back` out of `total` dollars over the orders of this payment, exact to the cent."""
    try:
        rows = _all_rows(lambda: get_db().table("job_orders").select("id,amount").eq("payment_session", session_id).order("id"))
        left, due = round(back * 100), round(total * 100)
        for r in rows:
            cents = round(float(r["amount"]) * 100)
            share = min(cents, -(-left * cents // due)) if due > 0 else 0
            left, due = left - share, due - cents
            get_db().table("job_orders").update({"refunded_amount": share / 100}).eq("id", r["id"]).execute()
    except Exception as exc:
        if not schema_missing(exc):
            raise
        log.error("Refund not counted in the revenue - run supabase/migration_018_modules_9_to_16.sql")


def end_refunded(session_id):
    """This payment was refunded in full: its days no longer count. A job without other paid time goes offline, and the
    employer can pay for it again. Returns how many jobs went offline."""
    def orders(column, values):
        return _all_rows(lambda: get_db().table("job_orders").select("id,job_id,days,created_at,payment_session")
                         .in_(column, values).order("id"))
    try:
        ids = sorted({o["job_id"] for o in orders("payment_session", [session_id]) if o["job_id"]})
        lines = orders("job_id", ids) if ids else []
    except Exception as exc:
        if not schema_missing(exc):
            raise
        log.error("Refunded job left online - run supabase/migration_013_order_payment.sql")
        return 0
    others = sorted({o["payment_session"] for o in lines if o["payment_session"]} - {session_id})
    gone = {session_id}
    if others:
        gone |= {p["stripe_session_id"] for p in get_db().table("payments").select("stripe_session_id")
                 .in_("stripe_session_id", others).eq("status", "refunded").execute().data or []}
    refresh()                                        # it may have been published on another server
    now, offline = _now(), 0
    for job in filter(None, map(get_job, ids)):
        paid_to = None                               # the end of the time that other payments still cover
        for o in lines:
            if o["job_id"] == job["id"] and o["payment_session"] not in gone:
                bought = _parse_ts(o["created_at"])
                paid_to = max(paid_to or bought, bought) + timedelta(days=o["days"] or DEFAULT_DAYS)
        new_end, old_end = max(paid_to or now, now), job.get("live_until") or job.get("ends_at")
        if not old_end or _parse_ts(old_end) <= new_end:
            continue
        fields = {"live_until": new_end.isoformat()}
        if new_end == now and job["status"] in POSTED:      # an ad that an admin stopped keeps that status
            fields["status"], offline = "Closed", offline + 1
        update_job(job["id"], **fields)
    return offline


def ordered_since(job_ids, since):
    """Which of these jobs got an order line at or after `since`."""
    rows = get_db().table("job_orders").select("job_id").in_("job_id", job_ids).gte("created_at", since).execute().data
    return {r["job_id"] for r in rows or []}


def _orders_since(day):
    """Orders with "amount" = what was kept after refunds."""
    def read(columns):
        return _all_rows(lambda: get_db().table("job_orders").select(columns).gte("created_at", day).order("id"))
    try:
        rows = read("id,amount,refunded_amount,created_at")
    except Exception as exc:
        if not schema_missing(exc):
            raise
        rows = read("id,amount,created_at")
    return [{**r, "amount": float(r.get("amount") or 0) - float(r.get("refunded_amount") or 0)} for r in rows]


# -------------------------------------------------------- admin / stats --
def platform_stats():
    db = get_db()
    # Let the database count rows instead of downloading every id.
    seekers = db.table("seekers").select("id", count="exact", head=True).execute().count or 0
    employers = db.table("employers").select("id", count="exact", head=True).execute().count or 0
    companies = employers - len(colleagues())
    orders = _orders_since(au_time.month_start())
    return {"total_users": seekers + employers, "employers": companies,
            "revenue_month": int(sum(float(o.get("amount") or 0) for o in orders))}


def revenue_by_month(months=6):
    """Job-posting revenue per calendar month in Sydney, oldest first, ending with the current month: [(label, amount)].
    Same source as platform_stats()["revenue_month"], so the chart and the revenue card always agree."""
    today = _now().astimezone(au_time.ZONE)
    keys = []
    for back in range(months - 1, -1, -1):
        total = today.year * 12 + today.month - 1 - back
        keys.append((total // 12, total % 12 + 1))
    sums = {k: 0.0 for k in keys}
    start = datetime(*keys[0], 1, tzinfo=au_time.ZONE).astimezone(timezone.utc).isoformat()
    for o in _orders_since(start):
        if not o.get("created_at"):
            continue
        when = _parse_ts(o["created_at"]).astimezone(au_time.ZONE)
        if (when.year, when.month) in sums:
            sums[when.year, when.month] += float(o.get("amount") or 0)
    return [(date(y, m, 1).strftime("%b"), int(sums[(y, m)])) for y, m in keys]


def reports():
    return get_db().table("admin_reports").select("*").order("id").execute().data or []


def add_report(job, seeker_id, reason):
    """A job seeker reports a job. Returns False if this person has already reported it."""
    values = {"type": "Job listing", "reason": reason, "target": f"{job['title']} — {job['company']}"}
    try:
        get_db().table("admin_reports").insert({**values, "job_id": job["id"], "reporter_id": seeker_id}).execute()
    except Exception as exc:
        code = getattr(exc, "code", None)
        if code == "23505":
            return False
        if code not in ("PGRST204", "42703"):           # those two: columns missing until migration_008
            raise
        get_db().table("admin_reports").insert(values).execute()
    return True


def resolve_report(report_id):
    rows = get_db().table("admin_reports").update({"status": "Resolved"}).eq("id", report_id).execute().data
    return bool(rows)


# --------------------------------------------------------------- seeding --
def seed_demo_jobs(build_jobs, demo_reports):
    """First run only: copy the sample job board into Supabase so job search has test data."""
    db = get_db()
    if db.table("jobs").select("id").eq("is_demo", True).limit(1).execute().data:
        return 0
    rows = []
    for job in build_jobs():
        row = {k: job[k] for k in JOB_COLUMNS if k in job}
        row["id"] = job["id"]                      # keep the old ids so existing saved jobs / applications still match
        row["is_demo"] = True
        row["employer_id"] = None
        row["views"] = job.get("views", 0)
        row["created_at"] = (_now() - timedelta(days=job["posted_days_ago"])).isoformat()
        rows.append(row)
    db.table("jobs").insert(rows).execute()
    if not db.table("admin_reports").select("id").limit(1).execute().data:
        db.table("admin_reports").insert(demo_reports).execute()
    _invalidate()
    return len(rows)


# ------------------------------------------------------------ deletion --
def log_deletion(entity, entity_id, actor_role, actor_id=None, detail=""):
    """Best-effort audit trail (table created by migration_004). Never blocks a deletion."""
    try:
        get_db().table("deletion_log").insert({"entity": entity, "entity_id": entity_id, "actor_role": actor_role,
                                               "actor_id": actor_id, "detail": (detail or "")[:300]}).execute()
    except Exception as exc:
        log.info("deletion_log not written (%s)", exc)


def deletions(limit=50):
    """The deletion history for admins, newest first."""
    try:
        return get_db().table("deletion_log").select("*").order("id", desc=True).limit(limit).execute().data or []
    except Exception as exc:
        log.warning("Deletion history not available (%s)", type(exc).__name__)
        return []


def employer_history(employer_id, payments=False):
    """What happened with an employer, newest first, for admins: jobs, payments, deletions and notices sent to them."""
    def rows(table, **match):
        query = get_db().table(table).select("*")
        for col, value in match.items():
            query = query.eq(col, value)
        return query.order("id", desc=True).limit(100).execute().data or []
    out = [{"at": r["created_at"], "what": "Job written", "detail": f"{r['title']} (now: {_shape(r, {})['status']})"}
           for r in rows("jobs", employer_id=employer_id)]
    out += [{"at": r["created_at"], "what": f"{r['entity'].capitalize()} deleted by the employer", "detail": r["detail"]}
            for r in rows("deletion_log", actor_role="employer", actor_id=employer_id)]
    if payments:
        out += [{"at": r["created_at"], "what": "Payment" if r["status"] == "paid" else "Payment not finished",
                 "detail": f"{r['amount']:.2f} {r['currency'].upper()}"} for r in rows("payments", employer_id=employer_id)]
    try:
        out += [{"at": r["created_at"], "what": "Notice sent", "detail": f"{r['title']}. {r['body']}"}
                for r in rows("notifications", employer_id=employer_id) if r["kind"] in ("job", "ending", "ended", "admin")]
    except Exception as exc:
        log.warning("Notices not available (%s). Run supabase/migration_008.", type(exc).__name__)
    return sorted(out, key=lambda e: str(e["at"]), reverse=True)[:100]


def delete_application(application_id, employer=None, admin=False):
    """Permanently delete ONE application (and the cover note stored with it).
    - employer: allowed only if the application belongs to one of that employer's jobs
    - admin:    allowed for any application
    Returns (ok, message)."""
    if not possible_id(application_id):
        return False, "Application not found."
    try:
        rows = get_db().table("applications").select("id,job_id,seeker_id,status").eq("id", application_id).limit(1).execute().data or []
        if not rows:
            return False, "Application not found."
        app_row = rows[0]
        job = get_job(app_row["job_id"])
        if not admin:
            if not employer:
                return False, "Not allowed."
            if not job or not _owns(employer, job):
                return False, "You do not have permission to delete this application."
        files = message_files.paths([application_id])
        get_db().table("applications").delete().eq("id", application_id).execute()
        message_files.remove(files)
        log_deletion("application", application_id, "admin" if admin else "employer", None if admin else employer["id"],
                     f"job {app_row['job_id']} seeker {app_row['seeker_id']}")
        if job and app_row["status"] not in ANSWERED:
            import inbox
            inbox.application_removed(app_row, job)
        return True, "Application deleted."
    except Exception as exc:
        log.error("Failed to delete application %s: %s", application_id, exc)
        return False, "Failed to delete application."


def admin_applications(limit=60):
    """Recent applications across the platform for the admin record manager (names decrypted)."""
    try:
        apps = get_db().table("applications").select("*").order("applied_at", desc=True).limit(limit).execute().data or []
        if not apps:
            return []
        sids = list({a["seeker_id"] for a in apps})
        jids = list({a["job_id"] for a in apps})
        names = {r["id"]: encryption.decrypt_row("seekers", r) for r in get_db().table("seekers").select("id,email,full_name").in_("id", sids).execute().data or []}
        titles = {r["id"]: r for r in get_db().table("jobs").select("id,title,company").in_("id", jids).execute().data or []}
        out = []
        for a in apps:
            p, j = names.get(a["seeker_id"], {}), titles.get(a["job_id"], {})
            out.append({"id": a["id"], "seeker_id": a["seeker_id"], "seeker": (p.get("full_name") or "").strip() or p.get("email", "Seeker"),
                        "email": p.get("email", ""), "job": j.get("title", f"Job #{a['job_id']}"), "company": j.get("company", ""),
                        "status": a.get("stage") or a.get("status") or "", "applied": au_time.day(a.get("applied_at"))})
        return out
    except Exception as exc:
        log.warning("admin_applications failed: %s", exc)
        return []
