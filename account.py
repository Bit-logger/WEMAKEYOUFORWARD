"""Pages that work the same way for both account types: the sign-in check and account settings.

Addresses start with the role (/seeker/... or /employer/...), so a link in an email always opens the right login.
"""
import json
from functools import wraps

from flask import Blueprint, Response, flash, redirect, render_template, request, session, url_for

import auth_common
import encryption
import job_store
import security
import seeker_store
from db import end_sessions, get_db
from employer_auth import current_employer
from seeker_auth import current_seeker

bp = Blueprint("account", __name__)
ROLES = "<any(seeker,employer):role>"


@bp.before_request
def _check_csrf():
    if request.method == "POST" and auth_common.csrf_failed():
        return auth_common.csrf_bounce("index")


def signed_in(view):
    """Pass the signed-in account's row to the view as `me`, or ask for the login that matches the address."""
    @wraps(view)
    def wrapped(role, **kwargs):
        me = current_employer() if role == "employer" else current_seeker()
        if not me:
            flash("Log in to continue.", "info")
            return redirect(url_for(f"{role}.login", next=request.full_path.rstrip("?") if request.method == "GET" else None))
        if role == "employer" and not me["onboarding_complete"]:
            return redirect(url_for("employer.setup", next=request.path))
        return view(role=role, me=me, **kwargs)
    return wrapped


# ------------------------------------------------------------- settings --
@bp.get(f"/{ROLES}/account")
@signed_in
def settings(role, me):
    return render_template("account/settings.html", role=role, me=me,
                           jobs=job_store.jobs_for_employer(me) if role == "employer" else [],
                           email_on=me.get("email_notifications") is not False)


@bp.post(f"/{ROLES}/account/emails")
@signed_in
def save_emails(role, me):
    on = request.form.get("email_notifications") == "on"
    try:
        get_db().table(f"{role}s").update({"email_notifications": on}).eq("id", me["id"]).execute()
        flash("Email notifications are on." if on else "Email notifications are off.", "success")
    except Exception:           # column missing until migration_008 has been run
        flash("We couldn't save that right now. Please try again later.", "error")
    return redirect(url_for("account.settings", role=role))


@bp.post(f"/{ROLES}/account/password/reset")
@signed_in
def send_password_link(role, me):
    auth_common.request_password_reset(me["email"], f"{role}.reset_password")
    flash("Check your email for a link to choose a new password.", "success")
    return redirect(url_for("account.settings", role=role))


@bp.post(f"/{ROLES}/account/signout")
@signed_in
def sign_out_everywhere(role, me):
    if not end_sessions(me["email"]):
        flash("We couldn't sign you out everywhere. Please try again.", "error")
        return redirect(url_for("account.settings", role=role))
    session.clear()
    flash("You are signed out on all devices.", "success")
    return redirect(url_for(f"{role}.login"))


# ------------------------------------------------------- download my data --
DATA = {"seeker": ("applications", "saved_jobs", "saved_searches", "seeker_resumes", "seeker_cvs", "seeker_interview_plans",
                   "company_reviews", "notifications"),
        "employer": ("companies", "jobs", "job_orders", "notifications")}
INTERNAL = ("password_hash", "google_sub", "storage_path", "sessions_valid_after")


@bp.get(f"/{ROLES}/account/data")
@signed_in
def download_data(role, me):
    """Everything JOBFLEX keeps about this account, as one file (Australian Privacy Principle 12)."""
    if security.too_often(("data", role, me["id"]), 5):
        flash("Please wait a minute before you download your data again.", "error")
        return redirect(url_for("account.settings", role=role))

    def rows(table, column, value):
        found = get_db().table(table).select("*").eq(column, value).execute().data or []
        return [{k: x for k, x in encryption.decrypt_row(table, r).items() if k not in INTERNAL} for r in found]
    out = {"account": {k: x for k, x in me.items() if k not in INTERNAL}}
    if role == "seeker":
        out["profile"] = seeker_store.get_profile(me["id"])
    out |= {table: rows(table, f"{role}_id", me["id"]) for table in DATA[role]}
    if role == "seeker":
        out["messages"] = [m for a in out["applications"] for m in rows("messages", "application_id", a["id"])]
    return Response(json.dumps(out, ensure_ascii=False, indent=2, default=str), mimetype="application/json",
                    headers={"Content-Disposition": "attachment; filename=jobflex-my-data.json"})
