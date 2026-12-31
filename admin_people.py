"""Employers and job seekers for the admin pages: lists, one account in detail, search and files to download.

Only admin_manage.py calls this, after the permission checks. Names of job seekers are stored encrypted, so they are
searched here and not in the database. Searches arrive by POST: names and email addresses must not end up in web
addresses, because addresses are written to logs.
"""
import csv
import io
from collections import Counter

import admin_records as rec
import au_time
import cv_files
import db
import encryption
import job_store
import seeker_store
from db import get_db

PAGE_SIZE = rec.PAGE_SIZE
MAX_FOUND = 50


def _page(table, columns, number):
    """One page of a table, newest first: (rows, how many there are)."""
    start = (number - 1) * PAGE_SIZE
    try:
        res = get_db().table(table).select(columns, count="exact").order("created_at", desc=True).order("id", desc=True) \
            .range(start, start + PAGE_SIZE - 1).execute()
    except Exception as exc:
        if getattr(exc, "code", "") == "PGRST103":           # a page after the last one
            return [], 0
        raise
    return res.data or [], res.count or 0


def _matches(query, *values):
    text = " ".join(str(x or "") for x in values).lower()
    return all(word in text for word in query.lower().split())


# ------------------------------------------------------------- employers --
EMPLOYER_COLUMNS = "id,email,created_at,last_login_at,onboarding_complete"


def _with_company(rows):
    team = {c["id"]: c["owner_id"] for c in job_store.colleagues()}
    names = rec._employers([*(r["id"] for r in rows), *(team[r["id"]] for r in rows if r["id"] in team)])
    ads, live = Counter(), Counter()
    for job in job_store.all_jobs():
        if job["status"] != "Draft":
            ads[job.get("employer_id")] += 1
            live[job.get("employer_id")] += job_store.is_live(job)
    for r in rows:
        owner = team.get(r["id"])
        r["team_of"] = (names.get(owner) or {}).get("name") or (f"employer {owner}" if owner else "")
        r["company"], r["owner_id"] = (names.get(r["id"]) or {}).get("name", ""), owner
        r["ads"], r["live"] = ads[r["id"]], live[r["id"]]
    return rows


def employers(number=1):
    rows, total = _page("employers", EMPLOYER_COLUMNS, number)
    return _with_company(rows), total


def find_employers(query):
    """By company name, email address or number."""
    rows = job_store._all_rows(lambda: get_db().table("employers").select(EMPLOYER_COLUMNS).order("id"))
    names = {c["employer_id"]: c["name"] for c in
             job_store._all_rows(lambda: get_db().table("companies").select("employer_id,name").order("employer_id"))}
    hits = [r for r in rows if _matches(query, names.get(r["id"]), r["email"], r["id"])]
    return _with_company(hits[::-1][:MAX_FOUND]), len(hits)


def employer(employer_id, payments=False):
    """One employer for the detail page, or None."""
    row = db.get_employer(employer_id)
    if not row:
        return None
    account = _with_company([{k: row.get(k) for k in EMPLOYER_COLUMNS.split(",")}])[0]
    jobs = [j for j in job_store.all_jobs() if j.get("employer_id") == employer_id]
    company = db.get_company(employer_id) or {}
    out = {**account, "company_row": company, "jobs": jobs, "team": job_store.colleagues(employer_id),
           "contact": " ".join(filter(None, [company.get("contact_first"), company.get("contact_last")])),
           "applications": sum(j["applications_count"] for j in jobs), "views": sum(j["views"] for j in jobs),
           "history": job_store.employer_history(employer_id, payments=payments), "paid": None}
    if payments:
        rows = get_db().table("job_orders").select("*").eq("employer_id", employer_id).order("id").limit(1000).execute().data or []
        out["paid"] = sum(float(r.get("amount") or 0) - float(r.get("refunded_amount") or 0) for r in rows)
    return out


# ----------------------------------------------------------- job seekers --
SEEKER_COLUMNS = "id,email,full_name,created_at,last_login_at"


def _with_counts(rows):
    rows = [encryption.decrypt_row("seekers", r) for r in rows]
    counts = Counter(a["seeker_id"] for a in rec._in_batches("applications", "seeker_id", "seeker_id", [r["id"] for r in rows]))
    for r in rows:
        r["applications"] = counts[r["id"]]
    return rows


def seekers(number=1):
    rows, total = _page("seekers", SEEKER_COLUMNS, number)
    return _with_counts(rows), total


def find_seekers(query):
    """By name, email address or number."""
    rows = job_store._all_rows(lambda: get_db().table("seekers").select(SEEKER_COLUMNS).order("id"))
    hits = [r for r in (encryption.decrypt_row("seekers", r) for r in rows) if _matches(query, r["full_name"], r["email"], r["id"])]
    return _with_counts(hits[::-1][:MAX_FOUND]), len(hits)


def seeker(seeker_id):
    """One job seeker for the detail page, or None. Only what an admin needs to help or to stop somebody: not the
    profile texts, the CV or the messages."""
    row = seeker_store.get_seeker(seeker_id)
    if not row:
        return None
    profile = seeker_store.get_profile(seeker_id)
    done, sections = seeker_store.profile_completion(row, profile)
    rows, total = rec.applications_page(seeker_id=seeker_id)
    return {"id": row["id"], "name": (row.get("full_name") or "").strip(), "email": row["email"],
            "created_at": row.get("created_at"), "last_login_at": row.get("last_login_at"), "completion": done,
            "missing": [s["label"] for s in sections if not s["done"]],
            "visible": profile["visible_to_employers"], "has_cv": bool(cv_files.get(seeker_id)),
            "applications": rows, "applications_total": total}


# ---------------------------------------------------------- quick search --
def quick_search(query, can):
    """For the search window: a few jobs and people that this admin may open. [{group, label, detail, url}]"""
    out = []
    if can("jobs.edit"):
        rows, _total = rec.jobs_page(query)
        out += [{"group": "Job ads", "label": j["title"], "detail": f"{j['company']}, {rec.job_state(j)[0].lower()}",
                 "url": f"/jobs/{j['id']}"} for j in rows[:5]]
    if can("users.manage"):
        out += [{"group": "Employers", "label": e["company"] or e["email"], "detail": e["email"] if e["company"] else "No company yet",
                 "url": f"/employers/{e['id']}"} for e in find_employers(query)[0][:5]]
        out += [{"group": "Job seekers", "label": s["full_name"] or s["email"], "detail": s["email"],
                 "url": f"/seekers/{s['id']}"} for s in find_seekers(query)[0][:5]]
    return out


# ------------------------------------------------------ files to download --
def _cell(value):
    """A text that starts like a formula would run when the file is opened in Excel: a ' in front stops that."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not isinstance(value, (int, float)) else text


def _jobs_file():
    yield ("Number", "Title", "Company", "Location", "Industry", "Status", "Online since", "Online until", "Views", "Applications")
    for j in job_store.all_jobs():
        yield (j["id"], j["title"], j["company"], j["location"], j["industry"], rec.job_state(j)[0],
               au_time.day(j.get("live_from")), au_time.day(j.get("ends_at")), j["views"], j["applications_count"])


def _employers_file():
    yield ("Number", "Company", "Email", "Belongs to the team of", "Registered", "Last login", "Job ads", "Online now")
    rows = job_store._all_rows(lambda: get_db().table("employers").select(EMPLOYER_COLUMNS).order("id"))
    for e in _with_company(rows):
        yield (e["id"], e["company"], e["email"], e["team_of"], au_time.day(e["created_at"]), au_time.day(e["last_login_at"]), e["ads"], e["live"])


def _seekers_file():
    yield ("Number", "Name", "Email", "Registered", "Last login", "Applications")
    rows = job_store._all_rows(lambda: get_db().table("seekers").select(SEEKER_COLUMNS).order("id"))
    for s in _with_counts(rows):
        yield (s["id"], s["full_name"], s["email"], au_time.day(s["created_at"]), au_time.day(s["last_login_at"]), s["applications"])


def _applications_file():
    yield ("Number", "Applied on", "Stage", "Job number", "Job", "Company", "Name", "Email")
    rows = job_store._all_rows(lambda: get_db().table("applications").select("id,job_id,seeker_id,stage,status,applied_at").order("id"))
    people, jobs = rec._seekers(r["seeker_id"] for r in rows), {j["id"]: j for j in job_store.all_jobs()}
    for r in rows:
        person, job = people.get(r["seeker_id"]) or {}, jobs.get(r["job_id"]) or {}
        yield (r["id"], au_time.day(r["applied_at"]), rec._stage(r), r["job_id"], job.get("title"), job.get("company"),
               person.get("name"), person.get("email"))


def _payments_file():
    yield ("Number", "Date", "Paid by", "For", "Amount", "Currency", "Given back", "Status", "Stripe reference")
    rows = job_store._all_rows(lambda: get_db().table("payments").select("*").order("id"))
    people = rec._employers(r.get("employer_id") for r in rows)
    for r in rows:
        who = people.get(r.get("employer_id")) or {}
        yield (r["id"], au_time.day(r["created_at"]), who.get("name") or who.get("email") or "Deleted account",
               r.get("description") or rec.KINDS.get(r.get("kind"), ""), float(r["amount"] or 0), str(r["currency"]).upper(),
               float(r.get("refunded_amount") or 0), rec.payment_state(r)[0], r.get("payment_intent") or r.get("stripe_session_id"))


FILES = {"jobs": ("jobs.edit", _jobs_file), "employers": ("users.manage", _employers_file),
         "seekers": ("users.manage", _seekers_file), "applications": ("applications.manage", _applications_file),
         "payments": ("payments.view", _payments_file)}


def csv_file(kind):
    """(text of the file, number of rows)"""
    out = io.StringIO()
    writer, rows = csv.writer(out), -1                      # the first line has the names of the columns
    for row in FILES[kind][1]():
        writer.writerow([_cell(x) for x in row])
        rows += 1
    return "\ufeff" + out.getvalue(), rows                  # the mark at the start tells Excel that it is UTF-8
