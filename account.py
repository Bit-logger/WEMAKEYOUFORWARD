"""Pages that work the same way for both account types: the sign-in check and account settings.

Addresses start with the role (/seeker/... or /employer/...), so a link in an email always opens the right login.
"""
import json
from functools import wraps

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, session, url_for

import admin_auth
import auth_common
import email_change
import employer_auth
import encryption
import job_store
import security
import seeker_auth
import seeker_store
import two_step
import validators
from db import end_sessions, get_db, get_employer
from employer_auth import current_employer, current_login, is_owner
from seeker_auth import current_seeker

bp = Blueprint("account", __name__)
ROLES = "<any(seeker,employer):role>"


@bp.before_request
def _check_csrf():
    if request.method == "POST" and auth_common.csrf_failed():
        return auth_common.csrf_bounce("index")


def personal(view):
    """Like signed_in, but `me` is the row of the person, not of the company: email address, password, two-step login."""
    @wraps(view)
    def wrapped(role, me, **kwargs):
        return view(role=role, me=current_login() if role == "employer" else me, **kwargs)
    return signed_in(wrapped)


def signed_in(view):
    """Pass the signed-in account's row to the view as `me`, or ask for the login that matches the address."""
    @wraps(view)
    def wrapped(role, **kwargs):
        me = current_employer() if role == "employer" else current_seeker()
        if not me and auth_common.wants_json():
            return jsonify({"ok": False, "error": "Please log in."}), 401
        if not me:
            flash("Log in to continue.", "info")
            return redirect(url_for(f"{role}.login", next=request.full_path.rstrip("?") if request.method == "GET" else None))
        if role == "employer" and not me["onboarding_complete"]:
            return redirect(url_for("employer.setup", next=request.path))
        return view(role=role, me=me, **kwargs)
    return wrapped


# ------------------------------------------------------------- settings --
@bp.get(f"/{ROLES}/account")
@personal
def settings(role, me):
    return _settings_page(role, me)


def _settings_page(role, me, errors=None, new_email=""):
    if email_change.check(me):
        flash("Your new email address is confirmed. Use it to log in from now on.", "success")
        return redirect(url_for("account.settings", role=role))
    return render_template("account/settings.html", role=role, me=me, errors=errors or {}, new_email=new_email,
                           jobs=job_store.jobs_for_employer(current_employer()) if role == "employer" else [],
                           owner=role == "seeker" or is_owner(), two_step=two_step.enabled(me),
                           email_on=me.get("email_notifications") is not False)


@bp.post(f"/{ROLES}/account/emails")
@personal
def save_emails(role, me):
    on = request.form.get("email_notifications") == "on"
    try:
        get_db().table(f"{role}s").update({"email_notifications": on}).eq("id", me["id"]).execute()
        flash("Email notifications are on." if on else "Email notifications are off.", "success")
    except Exception:           # column missing until migration_008 has been run
        flash("We couldn't save that right now. Please try again later.", "error")
    return redirect(url_for("account.settings", role=role))


@bp.post(f"/{ROLES}/account/password/reset")
@personal
def send_password_link(role, me):
    auth_common.request_password_reset(me["email"], f"{role}.reset_password")
    flash("Check your email for a link to choose a new password.", "success")
    return redirect(url_for("account.settings", role=role))


@bp.post(f"/{ROLES}/account/signout")
@personal
def sign_out_everywhere(role, me):
    if not end_sessions(me["email"]):
        flash("We couldn't sign you out everywhere. Please try again.", "error")
        return redirect(url_for("account.settings", role=role))
    session.clear()
    flash("You are signed out on all devices.", "success")
    return redirect(url_for(f"{role}.login"))


# --------------------------------------------------------- email address --
@bp.post(f"/{ROLES}/account/email")
@personal
def change_email(role, me):
    if not email_change.available(me):
        flash(NOT_YET, "error")
        return redirect(url_for("account.settings", role=role))
    new = validators.normalise_email(request.form.get("new_email"))
    if security.too_often(("email-change", role, me["id"]), 5, 900):
        errors = {"form": email_change.SEND_LIMIT}
    else:
        errors = email_change.start(role, me, new, request.form.get("password", ""))
    if errors:
        return _settings_page(role, me, errors, new), 422
    _tell(me, "Your JOBFLEX email address is being changed",
          f"somebody who knows your password asked to change the email address of your JOBFLEX account to {new}.")
    flash(f"We sent a link to {new}, and maybe one to your old address. Open every link. Your address changes after that.", "success")
    return redirect(url_for("account.settings", role=role))


NOT_YET = "This is not available yet. Please try again later."


def _tell(me, subject, what):
    """A security email. It is sent whatever the email settings are."""
    auth_common.in_background(auth_common.email_with_retry, me["email"], subject,
                              f"Hello,\n\n{what}\n\nIf this was not you, choose a new password now and contact us.")


# --------------------------------------------------------- two-step login --
@bp.route(f"/{ROLES}/login/code", methods=["GET", "POST"])
def login_code(role):
    """The second step after the password (two_step.py)."""
    next_url = auth_common.safe_next(request.values.get("next"))
    if not two_step.waiting(role):
        flash("Log in with your password first.", "info")
        return redirect(url_for(f"{role}.login", next=next_url))
    error = None
    if request.method == "POST":
        row, error = finish_login(role, request.form.get("code", ""))
        if row:
            return (employer_auth if role == "employer" else seeker_auth)._after_login(row, next_url)
    cfg = (employer_auth if role == "employer" else seeker_auth).CFG
    return render_template("auth/login_code.html", cfg=cfg, role=role, next_url=next_url,
                           errors={"code": error} if error else {}), 200 if not error else 422


def finish_login(role, code):
    """Sign in the person who is waiting for the second step. Returns (row or None, error message)."""
    account_id = two_step.waiting(role)
    row = (get_employer if role == "employer" else seeker_store.get_seeker)(account_id)
    if not row:
        session.pop("two_step", None)
        return None, "Log in with your password first."
    if two_step.enabled(row) and (error := two_step.verify(role, row, code)):
        return None, error
    (employer_auth if role == "employer" else seeker_auth)._start_session(row["id"])
    return row, None


@bp.route(f"/{ROLES}/account/two-step", methods=["GET", "POST"])
@personal
def two_step_login(role, me):
    if not two_step.available(me):
        flash(NOT_YET, "error")
        return redirect(url_for("account.settings", role=role))
    error, codes, code = None, None, request.form.get("code", "")
    if request.method == "POST" and two_step.enabled(me):
        error = two_step.verify(role, me, code)
        if not error:
            two_step.turn_off(role, me["id"])
            _tell(me, "Two-step login is off", "two-step login was turned off for your JOBFLEX account.")
            flash("Two-step login is off.", "success")
            return redirect(url_for("account.settings", role=role))
    elif request.method == "POST":
        codes = two_step.turn_on(role, me, code)
        if codes:
            _tell(me, "Two-step login is on", "two-step login was turned on for your JOBFLEX account.")
        else:
            error = "That code is not right. Check that you scanned the picture below, and enter the code your app shows now."
    secret = None if codes or two_step.enabled(me) else two_step.new_secret()
    return render_template(
        "account/two_step.html", role=role, on=two_step.enabled(me), codes=codes, error=error, secret=secret,
        qr=secret and admin_auth.totp_qr_svg(admin_auth.otpauth_uri(me["email"], secret, "JOBFLEX"))), 422 if error else 200


# ------------------------------------------------------- download my data --
DATA = {"seeker": ("applications", "saved_jobs", "saved_searches", "seeker_resumes", "seeker_cvs", "seeker_interview_plans",
                   "company_reviews", "notifications"),
        "employer": ("companies", "jobs", "job_orders", "notifications")}
INTERNAL = ("password_hash", "google_sub", "storage_path", "sessions_valid_after", "totp_secret", "totp_last_step",
            "recovery_codes", "new_email_user")


@bp.get(f"/{ROLES}/account/data")
@personal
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
