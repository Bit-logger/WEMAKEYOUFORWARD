"""Notifications (the bell) and messages between an employer and someone who applied to one of their jobs.

A conversation belongs to one application: only the applicant and the employer who owns the job can open it.
Needs supabase/migration_008; until it has been run both lists are simply empty.
"""
import logging
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

import auth_common
import au_time
import data
import encryption
import job_store
import message_files
import security
import seeker_store
import settings_store
import validators as v
from account import ROLES, signed_in
from db import Unavailable, get_db, schema_missing

log = logging.getLogger(__name__)
bp = Blueprint("inbox", __name__)
MAX_MESSAGE = 2000
MESSAGE_LIMIT = 25          # messages each side may send about one application; after that they use email or phone


@bp.before_request
def _check_csrf():
    if request.method == "POST" and not request.path.startswith("/api/") and auth_common.csrf_failed():     # /api/: see app.py
        return auth_common.csrf_bounce("index")


def _now():
    return datetime.now(timezone.utc).isoformat()


# -------------------------------------------------------- notifications --
def _unread(role, account_id):
    return get_db().table("notifications").select("kind,link").eq(f"{role}_id", account_id).is_("read_at", "null")


def unread_counts(role, account_id):
    """{"bell": n, "messages": n} for the badges in the top bar."""
    try:
        kinds = [r["kind"] for r in _unread(role, account_id).limit(200).execute().data or []]
    except Exception as exc:
        log.info("Notifications not available (%s)", type(exc).__name__)
        kinds = []
    messages = kinds.count("message")
    return {"bell": len(kinds) - messages, "messages": messages}


def notify(role, account_id, kind, title, body="", link="", application_id=None, once=False,
           email_only=""):
    """Add a notification and email it. Never raises: the action it reports has already happened.
    once=True: skip it while an earlier one with the same link is still unread (no flood of emails).
    email_only: extra text for the email.
    Texts must not contain people's names or private details: they are stored unencrypted."""
    if not account_id:
        return                                              # sample jobs have no employer account
    try:
        if once and _unread(role, account_id).eq("link", link).limit(1).execute().data:
            return
        get_db().table("notifications").insert({
            f"{role}_id": account_id, "kind": kind, "title": title[:200], "body": body[:500], "link": link,
            "application_id": application_id}).execute()
    except Exception as exc:
        log.warning("Notification not saved (%s). Run supabase/migration_008.", type(exc).__name__)
    try:
        people = get_db().table(f"{role}s").select("*").eq("id", account_id).limit(1).execute().data or []
        if role == "employer":
            people += job_store.colleagues(account_id)
        people = [p["email"] for p in people if p.get("email_notifications") is not False and not p.get("is_demo")]
        if people:
            base = auth_common.public_base()
            text = "\n\n".join(filter(None, [
                "Hello,", body or title, email_only,
                f"Open JOBFLEX: {base}{link}" if base else "Log in to JOBFLEX to see it.",
                "You can turn these emails off" + (f": {base}/{role}/account" if base else " in your account settings.")]))
            for address in people:
                auth_common.in_background(auth_common.email_with_retry, address, title, text)
    except Exception as exc:
        log.warning("Notification email not sent (%s)", type(exc).__name__)


def _mark_read(role, account_id, **match):
    query = get_db().table("notifications").update({"read_at": _now()}).eq(f"{role}_id", account_id).is_("read_at", "null")
    for column, value in match.items():
        query = query.eq(column, value)
    query.execute()


@bp.get(f"/{ROLES}/notifications")
@signed_in
def notifications(role, me):
    try:
        rows = [r for r in get_db().table("notifications").select("*").eq(f"{role}_id", me["id"])
                .order("id", desc=True).limit(100).execute().data or [] if r["kind"] != "message"]
        for kind in {r["kind"] for r in rows if not r["read_at"]}:
            _mark_read(role, me["id"], kind=kind)
    except Exception as exc:
        if not schema_missing(exc):                         # before migration_008 there are none; an outage is an error
            raise
        rows = []
    return render_template("inbox/notifications.html", role=role, rows=rows)


# ------------------------------------------------------------- messages --
def conversation_link(role, application_id):
    return f"/{role}/messages/{application_id}"


def _conversation(role, me, application_id):
    """(application, job) if this account is part of the conversation, else None."""
    if role == "seeker":
        application = seeker_store.get_application(me["id"], application_id)
    else:
        application = job_store.applicant_for_employer(me, application_id)
    job = data.get_job(application["job_id"]) if application else None
    return (application, job) if job else None


class MessagesUnavailable(Unavailable):
    message = "Your messages can't be loaded right now. Please try again."


def _or_nothing(read, nothing):
    """read(); `nothing` while the tables do not exist yet. Any other database problem is said, not hidden."""
    try:
        return read()
    except Exception as exc:
        if schema_missing(exc):
            return nothing
        if isinstance(exc, Unavailable):
            raise
        log.error("Messages could not be read (%s)", type(exc).__name__)
        raise MessagesUnavailable from exc


def blocked_by(application_id):
    """The sides ("employer", "seeker") that blocked this conversation."""
    return _or_nothing(lambda: {r["blocked_by"] for r in get_db().table("conversation_blocks").select("blocked_by")
                                .eq("application_id", application_id).execute().data or []}, set())


def set_block(role, application_id, on):
    table = get_db().table("conversation_blocks")
    if on:
        table.upsert({"application_id": application_id, "blocked_by": role}, on_conflict="application_id,blocked_by").execute()
    else:
        table.delete().eq("application_id", application_id).eq("blocked_by", role).execute()


def report(role, application, job, reason):
    """Put the conversation on the admin's list of reports. True when it is a new report. No message is copied."""
    side = "job seeker" if role == "seeker" else "employer"
    target = f"Conversation no. {application['id']}, reported by the {side}: {job['title']} at {job['company']}"
    if get_db().table("admin_reports").select("id").eq("target", target).eq("status", "Open").limit(1).execute().data:
        return False
    get_db().table("admin_reports").insert({"type": "Conversation", "reason": reason, "target": target}).execute()
    return True


def _messages(application_ids):
    """Messages of these applications, oldest first."""
    out = []
    for start in range(0, len(application_ids), 200):       # ids travel in the URL, so ask in short batches
        ids = application_ids[start:start + 200]
        out += job_store._all_rows(lambda: get_db().table("messages").select("*").in_("application_id", ids).order("id"))
    return [encryption.decrypt_row("messages", m) for m in out]


def _people(role, me):
    """{application id: who the conversation is with} for this account."""
    if role == "employer":
        return {c["id"]: {"name": c["name"], "job": c["job_title"], "initials": c["avatar_initials"]}
                for c in job_store.candidates_for_employer(me)}
    out = {}
    for application in seeker_store.get_applications(me["id"]):
        if job := data.get_job(application["job_id"]):
            out[application["id"]] = {"name": job["company"], "job": job["title"], "initials": job["company_initials"],
                                       "logo": job.get("company_logo")}
    return out


def messages_left(role, thread):
    """How many more messages this side may send in a conversation."""
    return max(0, MESSAGE_LIMIT - sum(1 for m in thread if m["sender"] == role))


def clean_body(value):
    return (value if isinstance(value, str) else "").replace("\r\n", "\n").strip()


def send_message(role, me, application, job, body, upload=None):
    """Used by the page and the API. upload: a file from the form. Returns (HTTP status, error message or None)."""
    if not body and not upload:
        return 422, "Write a message first."
    if len(body) > MAX_MESSAGE:
        return 422, f"Messages can have up to {MAX_MESSAGE:,} characters."
    if security.too_often(("message", role, me["id"]), 20):
        return 429, "You're sending messages too quickly. Please wait a minute."
    file = {}
    try:
        if blocked := blocked_by(application["id"]):
            return 403, ("You blocked this conversation. Unblock it to write again." if role in blocked else
                         "This conversation is closed, so your message was not sent.")
        sent = get_db().table("messages").select("id").eq("application_id", application["id"]).eq("sender", role) \
            .limit(MESSAGE_LIMIT).execute().data or []
        if len(sent) >= MESSAGE_LIMIT:
            return 409, f"You have sent all {MESSAGE_LIMIT} messages for this application. Continue by email or phone."
        file = message_files.save(application["id"], upload) if upload else {}
        get_db().table("messages").insert(encryption.encrypt_row("messages", {
            "application_id": application["id"], "sender": role, "body": body, **file})).execute()
    except message_files.FileError as exc:
        return 422, str(exc)
    except Exception as exc:
        if file:
            message_files.remove([file["file_path"]])       # never leave a file that no message shows
        log.error("Message not saved (%s)", type(exc).__name__)
        return 503, "Your message was not sent. Please try again."
    other = "seeker" if role == "employer" else "employer"
    notify(other, application["seeker_id"] if other == "seeker" else job.get("employer_id"), "message",
           f"New message about {job['title']}", f"You have a new message about the {job['title']} job.",
           conversation_link(other, application["id"]), application["id"], once=True)
    return 201, None


@bp.get(f"/{ROLES}/messages")
@signed_in
def messages(role, me):
    people = _or_nothing(lambda: _people(role, me), {})
    latest = _or_nothing(lambda: {m["application_id"]: m for m in _messages(list(people))}, {})
    unread = _or_nothing(lambda: {r["link"] for r in _unread(role, me["id"]).eq("kind", "message").execute().data or []}, set())
    rows = [{**people[i], "id": i, "last": m, "unread": conversation_link(role, i) in unread}
            for i, m in sorted(latest.items(), key=lambda item: -item[1]["id"])]
    return render_template("inbox/messages.html", role=role, rows=rows)


@bp.route(f"/{ROLES}/messages/<int:application_id>", methods=["GET", "POST"])
@signed_in
def conversation(role, me, application_id):
    found = _conversation(role, me, application_id)
    if not found:
        abort(404)
    application, job = found
    here = url_for("inbox.conversation", role=role, application_id=application_id)
    draft = ""
    if request.method == "POST":
        draft = clean_body(request.form.get("body"))
        upload = request.files.get("file")
        _status, error = send_message(role, me, application, job, draft, upload if upload and upload.filename else None)
        if not error:
            return redirect(here)
        flash(error, "error")
    thread = read_thread(role, me, application_id)
    person = _people(role, me).get(application_id) or {"name": "Conversation", "job": job["title"], "initials": "?"}
    return render_template("inbox/conversation.html", role=role, thread=thread, person=person, job=job, draft=draft, application_id=application_id,
                           max_message=MAX_MESSAGE, message_limit=MESSAGE_LIMIT, left=messages_left(role, thread),
                           blocked=blocked_by(application_id), file_types=message_files.TYPES, accept=message_files.ACCEPT)


def read_thread(role, me, application_id):
    """The whole conversation. Reading it clears its notification."""
    thread = _or_nothing(lambda: _messages([application_id]), [])
    try:
        _mark_read(role, me["id"], link=conversation_link(role, application_id))
    except Exception as exc:
        log.warning("Notification not marked as read (%s)", type(exc).__name__)
    return thread


@bp.get(f"/{ROLES}/messages/<int:application_id>/file/<int:message_id>")
@signed_in
def message_file(role, me, application_id, message_id):
    """A file from a conversation this account belongs to."""
    if not _conversation(role, me, application_id):
        abort(404)
    message = next((m for m in _or_nothing(lambda: _messages([application_id]), []) if m["id"] == message_id), None)
    if not message or not message.get("file_path"):
        abort(404)
    try:
        return redirect(message_files.link(message))
    except Exception as exc:
        log.error("Message file could not be opened (%s)", type(exc).__name__)
        raise MessagesUnavailable from exc


@bp.post(f"/api/{ROLES}/messages/<int:application_id>/block")
@bp.post(f"/api/{ROLES}/messages/<int:application_id>/report")
@signed_in
def api_conversation_action(role, me, application_id):
    found, body = _conversation(role, me, application_id), request.get_json(silent=True) or {}
    if not found:
        return jsonify({"ok": False, "error": "Application not found."}), 404
    try:
        if request.path.endswith("/block"):
            if not isinstance(body.get("blocked"), bool):
                return jsonify({"ok": False, "error": "Send blocked as true or false."}), 400
            set_block(role, application_id, body["blocked"])
            return jsonify({"ok": True, "message": "Blocked. Nobody can write here now." if body["blocked"] else "Unblocked."})
        reason = v.clean_text(body.get("reason"), 500)
        if len(reason) < 5:
            return jsonify({"ok": False, "error": "Say what is wrong in a few words."}), 400
        new = report(role, *found, reason)
        return jsonify({"ok": True, "message": "Thank you. Our team will look at this." if new
                        else "You have already reported this conversation."}), 201 if new else 200
    except Exception as exc:
        log.error("Conversation not changed (%s). Has supabase/migration_018 been run?", type(exc).__name__)
        return jsonify({"ok": False, "error": "This is not available right now. Please try again later."}), 503


# --------------------------------------------- what happened to an application --
def new_application(job):
    notify("employer", job.get("employer_id"), "application", f"New applicant for {job['title']}",
           f"Someone applied for your {job['title']} job. Open your applicants board to see their profile.",
           f"/applicants?job={job['id']}", once=True)


def application_withdrawn(job):
    """Tell the employer. Without a name: notifications are stored unencrypted."""
    notify("employer", job.get("employer_id"), "application", f"An applicant withdrew: {job['title']}",
           f"Someone withdrew their application for your {job['title']} job. It is no longer on your applicants board.",
           f"/applicants?job={job['id']}#withdrawn", once=True)       # its own link: "new applicant" must not hide it


def application_removed(application, job):
    notify("seeker", application["seeker_id"], "job", f"Application removed: {job['title']}",
           f"Your application for the {job['title']} job at {job['company']} was removed. It is no longer in your list of "
           "applications.", "/seeker/applications")


# --------------------------------------------- what happened to an employer's job --
JOB_NEWS = {
    "Approved": ("Your job is online", "JOBFLEX approved your {title} job. Job seekers can see it now."),
    "Rejected": ("Your job was not approved", "JOBFLEX took your {title} job offline because it was not approved. "
                 "You can correct it and send it again from your dashboard. The paid days stand still for up to 2 days "
                 "while it waits."),
    "Suspended": ("Your job was suspended", "JOBFLEX suspended your {title} job. Job seekers can't see it."),
    "Review": ("Your job is being reviewed", "JOBFLEX is reviewing your {title} job. Job seekers can't see it until that is done."),
    "Deleted": ("Your job was deleted", "JOBFLEX deleted your {title} job and its applications."),
}
WARN_DAYS = 3
ENDED_DAYS = 14             # no news about jobs that ended longer ago


def job_moderated(job, status, reason=""):
    title, body = JOB_NEWS[status]
    notify("employer", job.get("employer_id"), "job", f"{title}: {job['title']}",
           " ".join(filter(None, [body.format(title=job["title"]), reason and f"Reason: {reason}"])), "/dashboard/employer")


def job_end_notices():
    """Tell employers once when a paid job has at most WARN_DAYS days left. When it has ended, tell them and the
    applicants who are still waiting for an answer, once."""
    today = datetime.now(au_time.ZONE).date()
    for job in data.all_jobs():
        if not job.get("employer_id") or job.get("is_demo") or job["status"] not in ("Approved", job_store.EXPIRED):
            continue
        end = job_store.last_day(job)
        if not end:
            continue
        day = f"{end.day} {end:%B %Y}"
        if not job["ended"] and end <= today + timedelta(days=WARN_DAYS):
            kind, title = "ending", f"Your job ends soon: {job['title']}"
            text = f"The last day of your {job['title']} job is {day}. You can add more days from your dashboard."
        elif job["ended"] and end >= today - timedelta(days=ENDED_DAYS):
            kind, title = "ended", f"Your job has ended: {job['title']}"
            text = (f"The paid time of your {job['title']} job ended on {day}. Job seekers can't see it any more. "
                    "Your applicants stay in your dashboard, where you can also post the job again.")
        else:
            continue
        if settings_store.claim(f"job-{kind}:{job['id']}:{end.isoformat()}"):
            notify("employer", job["employer_id"], kind, title, text, "/dashboard/employer")
            if kind == "ended":
                for a in job_store._open_applications([job["id"]]):
                    notify("seeker", a["seeker_id"], "job", f"Job closed: {job['title']}",
                           f"The {job['title']} job at {job['company']} is closed for new applicants. {job['company']} still "
                           "has your application and can contact you.", "/seeker/applications", a["id"])


def jobs_deleted(jobs, applications):
    """Tell the people whose applications went away with these jobs ({id: job})."""
    for a in applications:
        job = jobs[a["job_id"]]
        notify("seeker", a["seeker_id"], "job", f"Job removed: {job['title']}",
               f"The {job['title']} job at {job['company']} was removed from JOBFLEX, so your application for it is closed. "
               "It is no longer in your list of applications.", "/jobs")


STAGE_NEWS = {
    "Shortlisted": ("You've been shortlisted", "{company} shortlisted you for the {title} job."),
    "Interview": ("Interview invitation", "{company} wants to interview you for the {title} job."),
    "Offer": ("You have a job offer", "{company} wants to offer you the {title} job. Expect to hear from them about "
                                      "the details."),
    "Hired": ("You got the job", "{company} marked you as hired for the {title} job. Congratulations!"),
    "Rejected": ("Update on your application", "{company} has decided not to continue with your application for the "
                                               "{title} job."),
}


def stage_changed(application, job, stage, extra=""):
    """Tell the applicant. Moving someone back to "New" is only the employer tidying their board."""
    if stage in STAGE_NEWS:
        title, body = STAGE_NEWS[stage]
        body = body.format(company=job["company"], title=job["title"])
        notify("seeker", application["seeker_id"], "stage", f"{title}: {job['title']}", f"{body} {extra}".strip(),
               f"/seeker/applications?application={application['id']}#application-{application['id']}", application["id"])
