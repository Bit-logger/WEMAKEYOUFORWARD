"""The numbers of the admin area: a period compared with the one before it, and how the job market is doing.

Every number is counted from the database. Days are days in Sydney. Only admin_manage.py and app.py use this.
"""
from collections import Counter
from datetime import datetime, time, timedelta, timezone

import au_time
import job_store
from db import get_db
from job_alerts import STATES

# days: (label, length of one step in the chart, what a step is called)
PERIODS = {7: ("7 days", 1, "day"), 30: ("30 days", 1, "day"), 91: ("3 months", 7, "week"), 364: ("12 months", 28, "4 weeks")}
DEFAULT_PERIOD = 30
QUIET_DAYS = 7                              # an ad that is online this long without an application needs help


def period(value):
    return value if value in PERIODS else DEFAULT_PERIOD


def _today():
    return datetime.now(au_time.ZONE).date()


def _utc(day):
    """The first moment of a day in Sydney, as the database stores it."""
    return datetime.combine(day, time(0), au_time.ZONE).astimezone(timezone.utc).isoformat()


def _day(value):
    when = au_time.parse(value)
    return when.astimezone(au_time.ZONE).date() if when else None


def _created(table, since, column="created_at"):
    return job_store._all_rows(lambda: get_db().table(table).select(f"id,{column}").gte(column, since).order("id"))


def _name(day):
    return f"{day.day} {day:%b}"


def _series(key, label, days, events, money=False):
    """events: [(day, amount)] of this period and the one before it."""
    size, steps = PERIODS[days][1], days // PERIODS[days][1]
    start = _today() - timedelta(days=days - 1)
    now, before = [0.0] * steps, [0.0] * steps
    for day, amount in events:
        if day is None:
            continue
        step = (day - start).days // size
        if 0 <= step < steps:
            now[step] += amount
        elif -steps <= step < 0:
            before[step + steps] += amount
    total, earlier = sum(now), sum(before)
    change = round((total - earlier) / earlier * 100) if earlier else None
    rounded = lambda values: [round(x, 2) if money else int(x) for x in values]     # noqa: E731
    return {"key": key, "label": label, "money": money, "total": round(total, 2) if money else int(total),
            "before": round(earlier, 2) if money else int(earlier), "change": change, "now": rounded(now), "earlier": rounded(before)}


def _applications(since):
    return job_store._all_rows(lambda: get_db().table("applications").select("id,job_id,applied_at,stage,status")
                               .gte("applied_at", since).order("id"))


def _went_online(job):
    return _day(job.get("published_at") or job.get("live_from") or job.get("created_at"))


def overview(days, money=False, applications=None):
    """What the chart on the first page shows: {"steps": names of the steps, "series": [...]}"""
    today, size = _today(), PERIODS[days][1]
    start, since = today - timedelta(days=days - 1), _utc(today - timedelta(days=2 * days - 1))
    team = {c["id"] for c in job_store.colleagues()}
    applications = _applications(since) if applications is None else applications
    jobs = [j for j in job_store.all_jobs() if j["status"] != "Draft" and not j.get("is_demo")]
    one = lambda rows, column: [(_day(r[column]), 1) for r in rows]                 # noqa: E731
    series = [
        _series("applications", "Applications", days, one(applications, "applied_at")),
        _series("jobs", "Job ads published", days, [(_went_online(j), 1) for j in jobs]),
        _series("seekers", "New job seekers", days, one(_created("seekers", since), "created_at")),
        _series("employers", "New employers", days, one([r for r in _created("employers", since) if r["id"] not in team], "created_at"))]
    if money:
        series.append(_series("revenue", "Revenue", days, [(_day(o["created_at"]), o["amount"]) for o in job_store._orders_since(since)], money=True))
    names = [_name(start + timedelta(days=i * size)) for i in range(days // size)]
    if size > 1:
        names = [f"{n} to {_name(start + timedelta(days=(i + 1) * size - 1))}" for i, n in enumerate(names)]
    return {"steps": names, "series": series, "days": days, "label": PERIODS[days][0], "step": PERIODS[days][2]}


def stages(applications, days):
    """Where the applications of this period stand now: [(stage, how many, share in percent)]"""
    first = _today() - timedelta(days=days - 1)
    rows = [a for a in applications if (_day(a["applied_at"]) or first) >= first]
    counts = Counter("Rejected" if a.get("status") == "Rejected" else a.get("stage") or "New" for a in rows)
    return [(s, counts[s], round(counts[s] / len(rows) * 100) if rows else 0) for s in job_store.STAGES]


def _region(location):
    """'Perth, Western Australia, Australia' and 'Perth, WA' -> 'Western Australia'"""
    parts = [p.strip() for p in str(location or "").split(",") if p.strip()]
    names = [STATES.get(p.lower(), p.lower()) for p in reversed(parts)]
    state = next((name for name in names if name in STATES.values()), None)
    if state:
        return state.title()
    return parts[-2] if len(parts) > 1 else parts[0] if parts else "No place"


def _shares(counter, top=8):
    most = max(counter.values(), default=0)
    return [(name, n, round(n / most * 100)) for name, n in sorted(counter.items(), key=lambda x: (-x[1], x[0]))[:top] if n]


def market(days):
    """The Insights page: supply and demand by industry, places, the strongest ads and the ads without applicants."""
    today = _today()
    since = _utc(today - timedelta(days=2 * days - 1))
    first = today - timedelta(days=days - 1)
    applications = _applications(since)
    recent = Counter(a["job_id"] for a in applications if (_day(a["applied_at"]) or first) >= first)
    jobs = {j["id"]: j for j in job_store.all_jobs() if j["status"] != "Draft"}
    live = [j for j in jobs.values() if job_store.is_live(j)]
    ads, wanted = Counter(j["industry"] for j in live), Counter()
    for job_id, n in recent.items():
        if job_id in jobs:
            wanted[jobs[job_id]["industry"]] += n
    industries = [{"name": name, "ads": ads[name], "applications": wanted[name],
                   "per_ad": round(wanted[name] / ads[name], 1) if ads[name] else None} for name in {*ads, *wanted}]
    industries.sort(key=lambda r: (-r["applications"], -r["ads"], r["name"]))
    rate = lambda j: round(j["applications_count"] / j["views"] * 100, 1) if j["views"] >= j["applications_count"] and j["views"] else None  # noqa: E731
    top = [{"job": jobs[i], "recent": n, "rate": rate(jobs[i])} for i, n in recent.most_common(10) if i in jobs]
    quiet = sorted((j for j in live if not j["applications_count"] and j["posted_days_ago"] >= QUIET_DAYS),
                   key=lambda j: (-j["posted_days_ago"], j["id"]))
    views, received = sum(j["views"] for j in live), sum(j["applications_count"] for j in live)
    return {"applications": applications, "stages": stages(applications, days), "industries": industries,
            "places": _shares(Counter(_region(j["location"]) for j in live)), "top": top, "quiet": quiet[:10],
            "quiet_total": len(quiet), "live": len(live), "live_views": views, "live_applications": received,
            "live_rate": round(received / views * 100, 1) if views and views >= received else None}
