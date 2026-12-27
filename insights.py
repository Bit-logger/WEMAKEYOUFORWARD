"""The extra help on both dashboards, worked out from data JOBFLEX already has. No figure is estimated or invented:
when there is too little data the card says so.

Job seekers: invitations, skills that employers ask for, jobs that close soon, advertised salaries, recently viewed jobs.
Employers:   recommended candidates they can invite to apply, how each ad performs, applicants who wait for an answer.
"""
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, request, session

import data
import inbox
import job_store
import matching
import profile_store
import salary_guide
import seeker_store
from db import get_db
from employer_auth import current_company, current_employer, employer_required

log = logging.getLogger(__name__)
bp = Blueprint("insights", __name__)
CLOSING_DAYS = 7
EARLY_DAYS, EARLY_APPLICANTS = 3, 10        # an "early applicant": a new ad that few people applied for yet
VIEWED_MAX = 6
COUNTED_MAX = 100                           # job numbers kept in the visitor's cookie
WAITING_DAYS = 3
MAX_RECOMMENDED = 6
INVITES_PER_DAY = 20                        # per employer, so that nobody can flood job seekers with emails
MIN_VIEWS, MIN_ADS = 20, 5                  # an average is shown only with at least MIN_ADS ads of MIN_VIEWS views


# --------------------------------------------------------- job seekers --
def first_visit(job_id):
    """True the first time this browser opens the job, so that a refresh does not count as another view."""
    seen = session.get("counted", [])
    if job_id in seen:
        return False
    session["counted"] = [job_id, *seen][:COUNTED_MAX]
    return True


def remember_view(job_id):
    """Keep the last jobs a signed-in job seeker opened. It lives in their own session and is gone when they log out."""
    session["viewed"] = [job_id, *[i for i in session.get("viewed", []) if i != job_id]][:VIEWED_MAX]


def is_early(job):
    return job["posted_days_ago"] <= EARLY_DAYS and job["applications_count"] < EARLY_APPLICANTS


def wanted_skills(matches, profile, count=5):
    """Skills that the person's matching jobs ask for and that are not in their profile: [(skill, number of jobs)]."""
    have = {matching._key(s) for s in profile["skills"]}
    names, asked = {}, Counter()
    for m in matches:
        found = {matching._key(t) for t in m["matched"]} | have
        for key, tag in {matching._key(t): t for t in m["job"]["tags"]}.items():
            if key and key not in found:
                names.setdefault(key, tag)
                asked[key] += 1
    return [(names[k], n) for k, n in sorted(asked.items(), key=lambda x: (-x[1], x[0]))[:count]]


def closing_soon(saved, matches, applied_ids, count=4):
    """Saved and matching jobs that end within a week and that the person has not applied for."""
    jobs = {j["id"]: j for j in [*saved, *(m["job"] for m in matches)]
            if job_store.is_live(j) and j["id"] not in applied_ids
            and j["days_left"] is not None and j["days_left"] <= CLOSING_DAYS}
    return sorted(jobs.values(), key=lambda j: (j["days_left"], j["id"]))[:count]


def _job_link(job_id):
    return f"/jobs/{job_id}"


def invitations(seeker_id, applied_ids):
    """Live jobs that employers invited this person to and that they have not applied for."""
    try:
        rows = (get_db().table("notifications").select("link").eq("seeker_id", seeker_id).eq("kind", "invite")
                .order("id", desc=True).limit(20).execute().data or [])
    except Exception as exc:
        log.info("Invitations not available (%s)", type(exc).__name__)
        return []
    by_link = {_job_link(j["id"]): j for j in data.live_jobs() if j["id"] not in applied_ids}
    return [by_link[link] for link in dict.fromkeys(r["link"] for r in rows) if link in by_link][:3]


def for_seeker(seeker_id, profile, matches, saved, applied_ids):
    viewed = (data.get_job(i) for i in session.get("viewed", []))
    return {"invited": invitations(seeker_id, applied_ids), "skills": wanted_skills(matches, profile),
            "closing": closing_soon(saved, matches, applied_ids), "salary": salary_guide.for_jobs(m["job"] for m in matches),
            "viewed": [j for j in viewed if job_store.is_live(j)][:4]}


# ----------------------------------------------------------- employers --
def _rate(job):
    return min(100, round(100 * job["applications_count"] / job["views"])) if job["views"] else 0


def _tip(job):
    if job["days_left"] is not None and job["days_left"] <= CLOSING_DAYS:
        return "Ends soon. Pay for more time in My Job Listings to keep it online."
    if job["views"] >= MIN_VIEWS and not job["applications_count"]:
        return "People look but nobody applies. Invite matching candidates, and keep the must-haves short in your next ad."
    if job["views"] < MIN_VIEWS and job["posted_days_ago"] >= 3:
        return "Few people have seen it so far. Invite matching candidates to get it moving."
    return ""


def ad_performance(my_jobs, count=5):
    """How many viewers apply, for each live ad, next to the average of all live ads on JOBFLEX."""
    rates = [_rate(j) for j in data.live_jobs() if j["views"] >= MIN_VIEWS]
    average = round(sum(rates) / len(rates)) if len(rates) >= MIN_ADS and any(rates) else None
    ads = [{"job": j, "rate": _rate(j) if j["views"] >= MIN_VIEWS else None, "tip": _tip(j)}
           for j in my_jobs if job_store.is_live(j)]
    return {"average": average, "ads": sorted(ads, key=lambda a: (not a["tip"], -a["job"]["views"]))[:count]}


def waiting(candidates):
    """New applicants who have had no answer for some days, longest first."""
    limit = (date.today() - timedelta(days=WAITING_DAYS)).isoformat()
    return sorted((c for c in candidates if c["stage"] == "New" and "" < c["applied_date"] <= limit),
                  key=lambda c: c["applied_date"])


def _my_live_jobs(employer):
    return [j for j in data.jobs_for_employer(employer) if job_store.is_live(j)]


def _applied(job_ids):
    rows = job_store._all_rows(lambda: get_db().table("applications").select("id,job_id,seeker_id")
                               .in_("job_id", job_ids).order("id"))
    return {(r["job_id"], r["seeker_id"]) for r in rows}


def _invited(job_ids, since=None):
    def query():
        q = (get_db().table("notifications").select("id,link,seeker_id").eq("kind", "invite")
             .in_("link", [_job_link(i) for i in job_ids]))
        return (q.gte("created_at", since) if since else q).order("id")
    return {(int(r["link"].rsplit("/", 1)[1]), r["seeker_id"]) for r in job_store._all_rows(query)}


def recommended(employer):
    """The best matching job seekers who agreed to be found, each with the job that fits them best."""
    jobs = _my_live_jobs(employer)
    if not jobs:
        return []
    ids = [j["id"] for j in jobs]
    applied, invited, best = _applied(ids), _invited(ids), []
    for person in profile_store.visible():
        if not seeker_store.is_visible(person):
            continue
        scored = [(*matching.score_job(j, person), j) for j in jobs if (j["id"], person["seeker_id"]) not in applied]
        if scored:
            score, matched, job = max(scored, key=lambda s: (s[0], -s[2]["id"]))
            if score >= matching.MATCH_THRESHOLD:
                best.append((score, matched, job, person))
    best = sorted(best, key=lambda b: (-b[0], b[3]["seeker_id"]))[:MAX_RECOMMENDED]
    names = seeker_store.display_names([b[3]["seeker_id"] for b in best])
    return [{"id": p["seeker_id"], "name": names[p["seeker_id"]][0], "initials": names[p["seeker_id"]][1],
             "headline": p.get("headline") or "", "location": p.get("location") or "", "score": score, "matched": matched[:4],
             "job_id": job["id"], "job_title": job["title"], "invited": (job["id"], p["seeker_id"]) in invited}
            for score, matched, job, p in best]


UNAVAILABLE = "This is not available right now. Please try again later."


@bp.get("/api/employer/recommended")
@employer_required
def api_recommended():
    try:
        return jsonify({"ok": True, "candidates": recommended(current_employer())})
    except Exception as exc:
        log.warning("Recommended candidates not available (%s)", type(exc).__name__)
        return jsonify({"ok": False, "error": UNAVAILABLE}), 503


@bp.post("/api/employer/jobs/<int:job_id>/invite")
@employer_required
def api_invite(job_id):
    """Invite one job seeker to apply. They must have agreed to be found by employers."""
    body = request.get_json(silent=True)
    seeker_id = body.get("candidate_id") if isinstance(body, dict) else None
    if type(seeker_id) is not int:
        return jsonify({"ok": False, "error": "Choose a candidate."}), 400
    mine = _my_live_jobs(current_employer())
    job = next((j for j in mine if j["id"] == job_id), None)
    if not job:
        return jsonify({"ok": False, "error": "This job is not online."}), 404
    try:
        person = profile_store.load([seeker_id], with_history=False).get(seeker_id)
        if not person or not seeker_store.is_visible(person):
            return jsonify({"ok": False, "error": "This person can't be invited."}), 404
        if (job_id, seeker_id) in _applied([job_id]):
            return jsonify({"ok": False, "error": "This person has already applied."}), 409
        if (job_id, seeker_id) in _invited([job_id]):
            return jsonify({"ok": True, "message": "Already invited."})
        day = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        if len(_invited([j["id"] for j in mine], since=day)) >= INVITES_PER_DAY:
            return jsonify({"ok": False, "error": f"You can invite {INVITES_PER_DAY} people a day. Try again tomorrow."}), 429
        company = (current_company() or {}).get("name") or job["company"]
        inbox.notify("seeker", seeker_id, "invite", f"You are invited to apply: {job['title']}",
                     f"{company} thinks you could be a good fit for their {job['title']} job. Have a look and apply if you like it.",
                     _job_link(job_id))
        if (job_id, seeker_id) not in _invited([job_id]):       # notify() never raises, so check that it was saved
            raise RuntimeError("not saved")
    except Exception as exc:
        log.error("Invitation not sent (%s)", type(exc).__name__)
        return jsonify({"ok": False, "error": UNAVAILABLE}), 503
    return jsonify({"ok": True, "message": "Invitation sent."}), 201
