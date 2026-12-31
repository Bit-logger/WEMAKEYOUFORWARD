"""The admin's automation: small, repeated decisions that the website can make by itself.

Every rule has its own switch on the Automation page. The limits are the same for all of them:
* It never deletes, never moves money, never blocks an account and never publishes a review.
* It never touches a text that an admin has read or decided about, and never stops the same text twice.
* It acts only when nobody changed the ad since it was read (job_store.decide_unchanged).
* After MAX_STOPS stopped ads within a day it stops no more and tells the main admins: a wrong rule can't empty the website.
* When the settings can't be read it does nothing. Everything it does is in the audit log.

job_alerts.start() runs it every 15 minutes and after each payment, before job alerts are sent.
"""
import logging
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone

import admin_auth
import admin_desk as desk
import au_time
import auth_common
import inbox
import job_store
import services
import settings_store
from db import get_db, schema_missing

log = logging.getLogger(__name__)

KEY, RAN = "automation", "automation-ran"
STOPPED, TICKET = "auto-stopped:", "auto-fix:"   # + job id: what was stopped, and which ads may come back by themselves
MAX_STOPS = 10                  # ads taken offline within 24 hours, all rules together
MAX_TRIES = 3                   # so often the same ad is sent back; then an admin reads it
GOOD_ADS = 3                    # ads of an employer that were fine before new ones count as checked
REPORTERS = 3                   # different job seekers that reported the same ad
REPORTER_AGE = timedelta(days=1)            # accounts made just to report an ad don't count
MAIL_HOUR = 7                   # in Sydney
LATE = timedelta(hours=1)       # without a run for so long, the page says that something is wrong
ACTOR = {"id": None, "email": "Automation"}

# key: (on from the start, name, what it does). Rules that employers notice are off until an admin switches them on.
QUIET = {
    "check": (True, "Mark safe job ads as checked",
              f"Only when the employer already had {GOOD_ADS} good ads, nothing was ever rejected or reported, and the word check "
              "finds nothing. You read the rest."),
    "reports": (True, "Close reports you have answered", "When you reject or suspend an ad, its open reports are marked as resolved."),
    "email": (True, "Email me every morning", f"At {MAIL_HOUR} am in Sydney: what waits for you and what automation did. "
              "No email when there is nothing to say. It goes to the main admins."),
}
OFFLINE = {
    "money": (False, "Stop ads that ask applicants for money",
              "For example a registration fee or a deposit. The ad goes offline at once and waits for you."),
    "reported": (False, f"Stop an ad after {REPORTERS} reports",
                 f"{REPORTERS} different job seekers must report it. Accounts younger than a day don't count. The ad then waits for you."),
    "fix": (False, "Send back ads with an email address or phone number",
            "The employer is told what to change. When it is corrected, the ad goes online again without you."),
}
RULES = {**QUIET, **OFFLINE}
STATUS = {"money": "Review", "reported": "Review", "fix": "Rejected"}
TELL = {"money": "The text seems to ask applicants for money.", "reported": "Several job seekers reported this ad.",
        "fix": "An email address or phone number is in the text. Applicants must apply on JOBFLEX. Remove it and send the ad "
               "again: it then goes online by itself."}
NOTES = {"money": "Automation took it offline: the text seems to ask applicants for money.",
         "reported": "Automation took it offline: several job seekers reported it.",
         "fix": "Automation sent it back: an email address or phone number was in the text."}
DID = {"auto:stopped": "Took offline", "auto:online": "Put online again after the correction", "auto:checked": "Marked as checked",
       "auto:report-closed": "Closed a report", "auto:limit": "Reached its daily limit"}


# ------------------------------------------------------------ word checks --
# Stricter than the hints in admin_desk.py: a hint only helps to read, these take an ad offline.
_FEE = re.compile(r"\b(?:registration|training|application|processing|joining|uniform|placement) fee\b|\bdeposit (?:is )?required\b|"
                  r"\bwestern union\b|\b(?:buy|send|purchase)\b[^.!?\n]{0,30}\bgift cards?\b", re.I)
_NOT = re.compile(r"\b(?:no|not|never|without|zero|free of|covers?|we pay|paid by (?:us|the company))\b|n['’]t\b", re.I)
_PHONE = re.compile(r"(?<![\d+])(?:(?:\+61[\s-]?|0)4\d\d[\s-]?\d{3}[\s-]?\d{3}|(?:\+61[\s-]?[2378]|\(?0[2378]\)?)[\s-]?\d{4}[\s-]?\d{4})(?!\d)")


def asks_for_money(text):
    """A fee in a sentence that does not deny it ("There is no training fee")."""
    return any(_FEE.search(s) and not _NOT.search(s) for s in re.split(r"[.!?\n]+", text))


def _words(job):
    return f"{job['title']}\n{desk.words(job)}"


def has_contact(text):
    return bool(desk._EMAIL.search(text) or _PHONE.search(text))


# ---------------------------------------------------------------- settings --
def _now():
    return datetime.now(timezone.utc)


def _read(key):
    """Straight from the database. Raises when it can't be read: unknown settings must never count as "on"."""
    rows = get_db().table("app_settings").select("value").eq("key", key).limit(1).execute().data or []
    value = rows[0]["value"] if rows else {}
    return value if isinstance(value, dict) else {}


def config():
    """{"paused": bool, "on": {rule: when it was switched on, "" = from the start}}"""
    saved = _read(KEY)
    rules = saved.get("rules") if isinstance(saved.get("rules"), dict) else {}
    on = {}
    for key, (default, *_words) in RULES.items():
        since = rules.get(key, "" if default else None)
        if isinstance(since, str):
            on[key] = since
    return {"paused": saved.get("paused") is True, "on": on}


def switch(rule, on):
    """Switch one rule, or "all" of them, on or off."""
    now = config()
    if rule == "all":
        now["paused"] = not on
    elif on:
        now["on"].setdefault(rule, _now().isoformat())
    else:
        now["on"].pop(rule, None)
    ok, problem = settings_store.set(KEY, {"paused": now["paused"], "rules": {k: now["on"].get(k) for k in RULES}})
    if not ok:
        raise RuntimeError(problem)


# ------------------------------------------------------------------- tools --
def _drop(key):
    try:
        get_db().table("app_settings").delete().eq("key", key).execute()
    except Exception as exc:
        if not schema_missing(exc):                         # before migration_005 there is nothing to remove
            raise
    settings_store.forget(key)


def admin_decided(job_id):
    """An admin decides about this ad: automation must not put it online any more."""
    _drop(f"{TICKET}{job_id}")


def _settings_like(prefix):
    return job_store._all_rows(lambda: get_db().table("app_settings").select("key,value").like("key", prefix + "%").order("key"))


def _stops():
    """{job id: {fingerprint of the text: {"rule", "at"}}}"""
    out = {}
    for row in _settings_like(STOPPED):
        number, _, text = row["key"][len(STOPPED):].partition(":")
        if number.isdigit() and isinstance(row["value"], dict):
            out.setdefault(int(number), {})[text] = row["value"]
    return out


def _fingerprint(job):
    return desk._checked_key(job).rpartition(":")[2]


def _note(what, **details):
    admin_auth.audit(what, admin=ACTOR, **details)


def _main_admins():
    return [a["email"] for a in admin_auth.list_admins() if a.get("role") == "super_admin" and a.get("status") == "active" and a.get("email")]


def _mail(subject, lines):
    """To the main admins. The address of the admin area is secret and never in an email."""
    text = "\n\n".join(["Hello,", *lines, "Open your admin page to see more. You can change this under Automation."])
    for address in _main_admins():
        auth_common.in_background(auth_common.email_with_retry, address, subject, text)


class _Run:
    """What one run needs to know, and what it did."""

    def __init__(self, on):
        self.on, self.stops, self.stopped, self.limit = on, _stops(), [], False
        day = (_now() - timedelta(days=1)).isoformat()
        self.today = sum(1 for texts in self.stops.values() for s in texts.values() if str(s.get("at")) >= day)

    def after_switch(self, rule, when):
        """Only what happened after the rule was switched on: switching it on must not take old ads offline."""
        since, when = au_time.parse(self.on.get(rule)), au_time.parse(when)
        return since is None or bool(when and when >= since)

    def stop(self, job, rule):
        """Take one ad offline. False when that must not or could not be done."""
        text = _fingerprint(job)
        if text in self.stops.get(job["id"], {}):
            return False                                    # it was stopped before and an admin let it go online
        if self.today >= MAX_STOPS:
            self.limit = True
            return False
        key, record = f"{STOPPED}{job['id']}:{text}", {"rule": rule, "at": _now().isoformat()}
        if not settings_store.claim(key, record):           # another server is doing it
            return False
        done = False
        try:
            if rule == "fix":
                settings_store.set(f"{TICKET}{job['id']}", text)
            done = job_store.decide_unchanged(job, STATUS[rule])
        finally:
            if not done:
                _drop(key)
                if rule == "fix":
                    _drop(f"{TICKET}{job['id']}")
        if done:
            self.stops.setdefault(job["id"], {})[text] = record
            self.today += 1
            self.stopped.append((job, rule))
            _note("auto:stopped", job_id=job["id"], rule=rule)
            inbox.job_moderated(job, STATUS[rule], TELL[rule])
        return done


# ------------------------------------------------------------------- rules --
def _money(run):
    for job in desk.queue("new"):
        if run.after_switch("money", job["updated_at"]) and asks_for_money(_words(job)):
            run.stop(job, "money")


def _open_reports():
    return job_store._all_rows(lambda: get_db().table("admin_reports").select("id,job_id,reporter_id,created_at")
                               .eq("status", "Open").order("id"))


def _reported(run):
    who = {}
    for r in _open_reports():
        if r["job_id"] and r["reporter_id"] and run.after_switch("reported", r["created_at"]):
            who.setdefault(r["job_id"], {})[r["reporter_id"]] = r["created_at"]
    for job_id, people in who.items():
        if len(people) < REPORTERS:
            continue
        rows = get_db().table("seekers").select("id,created_at").in_("id", list(people)).execute().data or []
        real = [r for r in rows if au_time.parse(r["created_at"]) + REPORTER_AGE <= au_time.parse(people[r["id"]])]
        job = job_store.get_job(job_id)
        if len(real) >= REPORTERS and job_store.is_live(job) and not job.get("is_demo"):
            run.stop(job, "reported")


def _fix(run):
    for job in desk.queue("new"):
        if run.after_switch("fix", job["updated_at"]) and has_contact(_words(job)):
            run.stop(job, "fix")
    tickets = {int(r["key"][len(TICKET):]) for r in _settings_like(TICKET) if r["key"][len(TICKET):].isdigit()}
    if not tickets:
        return
    everyone = job_store.all_jobs()
    for job in [j for j in everyone if j["id"] in tickets and j["status"] == "Pending"]:
        text = _words(job)
        if has_contact(text):
            if len(run.stops.get(job["id"], {})) < MAX_TRIES:
                run.stop(job, "fix")
        elif not asks_for_money(text) and not any(serious for serious, _text in desk.hints(job, everyone)):
            end = job_store.paid_end(job)                   # without paid time left it stays with the admin
            if end and end > _now() and job_store.decide_unchanged(job, "Approved"):
                admin_decided(job["id"])
                _note("auto:online", job_id=job["id"])
                inbox.job_moderated(job, "Approved")


def _check(run):
    new = [j for j in desk.queue("new") if j.get("employer_id")]
    if not new:
        return
    everyone = job_store.all_jobs()
    mine = {j["employer_id"]: [] for j in new}
    for j in everyone:
        if j.get("employer_id") in mine and j["status"] != "Draft":
            mine[j["employer_id"]].append(j)
    read_by = desk.checked([j for ads in mine.values() for j in ads])
    reported = {r["job_id"] for r in _open_reports()}
    old = _now() - timedelta(days=desk.NEW_DAYS)

    def fine(j):
        """An admin has read it, or it was online for the whole time in which an admin could."""
        return read_by.get(j["id"]) == desk.BY_ADMIN or bool(j.get("published_at")) and job_store.went_live_at(j) < old
    for job in new:
        ads = mine[job["employer_id"]]
        if any(j["status"] in job_store.HELD or j["id"] in reported or j["id"] in run.stops for j in ads):
            continue
        if sum(1 for j in ads if j["id"] != job["id"] and fine(j)) < GOOD_ADS or desk.hints(job, everyone):
            continue
        if settings_store.claim(desk._checked_key(job), "auto"):
            _note("auto:checked", job_id=job["id"])


def _reports(_run):
    """Not for an ad that automation sent back: nobody has read its reports yet."""
    tickets = {r["key"][len(TICKET):] for r in _settings_like(TICKET)}
    for r in _open_reports():
        job = job_store.get_job(r["job_id"]) if r["job_id"] else None
        if job and job["status"] in ("Rejected", "Suspended") and str(job["id"]) not in tickets and job_store.resolve_report(r["id"]):
            _note("auto:report-closed", report_id=r["id"], job_id=job["id"])


def _email(_run):
    now = _now().astimezone(au_time.ZONE)
    if now.hour < MAIL_HOUR:
        return
    lines = [f"- {w['count']} {w['text']}" if not w["failed"] else f"- The list of {w['text']} could not be read."
             for w in desk.waiting(lambda _perm: True) if w["count"] or w["failed"]]
    due = len(services.due())
    if due:
        lines.append(f"- {due} service{'' if due == 1 else 's'} to renew soon")
    since = (_now() - timedelta(days=1)).timestamp()
    did = Counter(e["action"] for e in did_lately() or [] if e["ts"] >= since)
    done = [f"- {DID[action]}: {n}" for action, n in did.items()]
    if not (lines or done) or not settings_store.claim(f"auto-mail:{now.date().isoformat()}"):
        return
    _mail("JOBFLEX: what waits for you today" if lines else "JOBFLEX: nothing waits for you today", list(filter(None, [
        lines and "Waiting for you:\n" + "\n".join(lines), done and "Automation did this in the last 24 hours:\n" + "\n".join(done)])))


# Dangerous ads first. An ad that was just stopped is not looked at again.
WORK = {"money": _money, "reported": _reported, "fix": _fix, "check": _check, "reports": _reports, "email": _email}


# --------------------------------------------------------------------- run --
def run():
    """Every rule that is on. One broken rule does not stop the others. Safe on several servers at the same time."""
    try:
        now = config()
    except Exception as exc:
        if schema_missing(exc):
            return                                          # before migration_005 there are no settings
        raise
    if now["paused"]:
        return
    job_store.refresh()
    this, failed = _Run(now["on"]), []
    for rule, work in WORK.items():
        if rule not in now["on"]:
            continue
        try:
            work(this)
        except Exception as exc:                            # texts could hold private details: only the type is logged
            log.error("Automation rule %s failed (%s)", rule, type(exc).__name__)
            failed.append(rule)
    settings_store.set(RAN, {"at": _now().isoformat(), "failed": failed, "limit": this.limit})
    urgent = [f"- {job['title']}, {job['company']}: {TELL[rule]}" for job, rule in this.stopped if STATUS[rule] == "Review"]
    if urgent:
        _mail(f"JOBFLEX: {len(urgent)} job ad{'' if len(urgent) == 1 else 's'} stopped",
              ["Automation took this offline. It stays offline until you decide under Check jobs:\n" + "\n".join(urgent)])
    if this.limit and settings_store.claim(f"auto-limit:{au_time.day(_now())}"):
        _note("auto:limit", stopped=MAX_STOPS)
        _mail("JOBFLEX: automation stopped many job ads",
              [f"Automation took {MAX_STOPS} job ads offline within 24 hours. To be safe it takes no more offline for now. "
               "Look at Check jobs: either many bad ads came in, or a rule is too strict."])


_soon = {"waiting": False}
_lock = threading.Lock()


def run_soon():
    """After an employer or an admin changed something. Many calls together make one run."""
    with _lock:
        if _soon["waiting"]:
            return
        _soon["waiting"] = True

    def work():
        _soon["waiting"] = False
        run()
    try:
        auth_common.in_background(work)
    except Exception:
        _soon["waiting"] = False
        raise


# ---------------------------------------------------------------- the page --
def did_lately():
    """What automation did in the last weeks, newest first, from the audit log. None when that can't be read."""
    try:
        return [e for e in admin_auth.list_audit(months=2, limit=1000) if e.get("action") in DID]
    except Exception as exc:                                # the switches and the morning email work without it
        log.warning("Audit log not readable (%s)", type(exc).__name__)
        return None


def page():
    """Everything the Automation page shows."""
    now, ran = config(), _read(RAN)
    at = au_time.parse(ran.get("at"))
    since = _now() - timedelta(days=desk.NEW_DAYS)
    recent = [_words(j) for j in job_store.all_jobs() if job_store.is_live(j) and not j.get("is_demo") and job_store.went_live_at(j) >= since]
    did, events = did_lately(), []
    for e in (did or [])[:30]:
        details = e.get("details") or {}
        job = job_store.get_job(details.get("job_id"))
        events.append({"at": datetime.fromtimestamp(float(e.get("ts") or 0), timezone.utc).isoformat(), "what": DID[e["action"]],
                       "why": RULES[details["rule"]][1] if details.get("rule") in RULES else "", "job": job})
    return {"paused": now["paused"], "on": now["on"], "ran": desk.age(at) if at else "", "late": not at or _now() - at > LATE,
            "failed": [RULES[k][1] for k in ran.get("failed") or [] if k in RULES], "limit": bool(ran.get("limit")), "events": events, "unread": did is None,
            "would": {"money": sum(map(asks_for_money, recent)), "fix": sum(map(has_contact, recent))}}


def notes(jobs):
    """{job id: why automation took it offline}, for ads whose text has not changed since."""
    try:
        stops, out = _stops(), {}
    except Exception as exc:                                # only an explanation: the list of ads works without it
        log.warning("Notes of automation not readable (%s)", type(exc).__name__)
        return {}
    for job in jobs:
        rule = stops.get(job["id"], {}).get(_fingerprint(job), {}).get("rule")
        if rule in NOTES and not job_store.is_live(job):
            out[job["id"]] = NOTES[rule]
    return out
