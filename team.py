"""Colleagues: more than one person can work for a company, each with their own email address and password.

A colleague is a row in employers whose owner_id is the account that opened the company (migration_015).
employer_auth.current_employer() gives everybody the company's account, so jobs, applicants, messages and payments are
shared. The company profile, this page and deleting the company stay with the owner.
"""
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from itsdangerous import BadSignature, URLSafeSerializer

import auth_common as ac
import db
import employer_auth
import job_store
import security
import validators as v
from employer_auth import current_company, current_employer, current_login, employer_required, is_owner

bp = Blueprint("team", __name__, url_prefix="/employer/team")
log = logging.getLogger(__name__)
TABLE = "company_invites"
MAX_PEOPLE = 20                     # colleagues and open invitations of one company
DAYS = 7
NOT_YET = "Inviting colleagues is not available yet. Please try again later."


@bp.before_request
def _check_csrf():
    if request.method == "POST" and ac.csrf_failed():
        return ac.csrf_bounce("employer_dashboard")


def owner_required(view):
    @wraps(view)
    @employer_required
    def wrapped(*args, **kwargs):
        if not is_owner():
            flash("Only the person who opened the company account can manage the team.", "info")
            return redirect(url_for("employer_dashboard"))
        if "owner_id" not in current_login():               # migration_015 has not been run
            flash(NOT_YET, "error")
            return redirect(url_for("employer_dashboard"))
        return view(*args, **kwargs)
    return wrapped


# ------------------------------------------------------------ invitations --
def _signer():
    return URLSafeSerializer(current_app.secret_key, salt="team-invitation")


def _oldest():
    return (datetime.now(timezone.utc) - timedelta(days=DAYS)).isoformat()


def _token(invite):
    return _signer().dumps([invite["id"], invite["email"]])


def _invites(employer_id):
    return db.get_db().table(TABLE).select("*").eq("employer_id", employer_id).order("id").execute().data or []


def _invite(token):
    """The open invitation of this link, or None: changed, used, withdrawn or too old."""
    try:
        invite_id, email = _signer().loads(token)
    except (BadSignature, ValueError, TypeError):
        return None
    rows = db.get_db().table(TABLE).select("*").eq("id", invite_id).eq("email", email).gte("created_at", _oldest()) \
        .limit(1).execute().data
    return rows[0] if rows else None


@bp.get("")
@owner_required
def overview():
    me = current_employer()
    open_since = _oldest()
    invites = [{**i, "open": i["created_at"] >= open_since, "link": ac.external_url("team.join", token=_token(i))}
               for i in _invites(me["id"])]
    return render_template("employer/team.html", me=me, invites=invites, colleagues=job_store.colleagues(me["id"]),
                           days=DAYS, max_people=MAX_PEOPLE)


@bp.post("/invite")
@owner_required
def invite():
    me, email = current_employer(), v.normalise_email(request.form.get("email"))
    problem = v.validate_company_email(email)
    known = db.get_employer_by_email(email) if not problem else None
    invites = _invites(me["id"])
    if problem:
        pass
    elif known and (known["id"] == me["id"] or known.get("owner_id") == me["id"]):
        problem = "This person is already in your team."
    elif known and (known["onboarding_complete"] or known.get("owner_id")):
        problem = "This email address already has its own employer account on JOBFLEX, so it can't join your team."
    elif email not in [i["email"] for i in invites] and len(invites) + len(job_store.colleagues(me["id"])) >= MAX_PEOPLE:
        problem = f"A team can have {MAX_PEOPLE} colleagues. Remove somebody first."
    elif security.too_often(("team-invite", me["id"]), 20, 3600):
        problem = "You sent many invitations. Please wait an hour."
    if problem:
        flash(problem, "error")
        return redirect(url_for("team.overview"))
    row = db.get_db().table(TABLE).upsert(
        {"employer_id": me["id"], "email": email, "created_at": datetime.now(timezone.utc).isoformat()},
        on_conflict="employer_id,email").execute().data[0]
    base = ac.public_base()
    if base and os.environ.get("SMTP_HOST"):
        company = (current_company() or {}).get("name") or "A company"
        ac.in_background(ac.email_with_retry, email, "You are invited to a team on JOBFLEX",
                         f"Hello,\n\n{company} invites you to work on their jobs and applicants on JOBFLEX.\n\n"
                         f"Open this link within {DAYS} days to choose your password:\n"
                         f"{base}{url_for('team.join', token=_token(row))}\n\n"
                         "If you don't know this company, you can ignore this email.")
        flash(f"We sent an invitation to {email}. You can also copy the link below.", "success")
    else:
        flash(f"The invitation for {email} is ready. Copy the link below and send it to them.", "success")
    return redirect(url_for("team.overview"))


@bp.post("/invitations/<int:invite_id>/withdraw")
@owner_required
def withdraw(invite_id):
    db.get_db().table(TABLE).delete().eq("id", invite_id).eq("employer_id", current_employer()["id"]).execute()
    flash("The invitation is withdrawn. Its link does not work any more.", "success")
    return redirect(url_for("team.overview"))


@bp.post("/<int:colleague_id>/remove")
@owner_required
def remove(colleague_id):
    me = current_employer()
    person = next((c for c in job_store.colleagues(me["id"]) if c["id"] == colleague_id), None)
    if not person:
        flash("This person is not in your team.", "error")
        return redirect(url_for("team.overview"))
    ok, _message = job_store.delete_employer_account(colleague_id)
    if ok:
        job_store.log_deletion("employer", colleague_id, "employer", me["id"], "Team member")
        flash(f"{person['email']} is removed and can't log in any more.", "success")
    else:
        flash("We couldn't remove this person right now. Please try again.", "error")
    return redirect(url_for("team.overview"))


# ---------------------------------------------------------- joining a team --
@bp.route("/join/<token>", methods=["GET", "POST"])
def join(token):
    """Works without logging in: the link in the invitation email leads here."""
    try:
        found = _invite(token)
    except Exception as exc:
        if not db.schema_missing(exc):
            raise
        found = None
    company = db.get_company(found["employer_id"]) if found else None
    if not company:
        return render_template("employer/join.html", cfg=employer_auth.CFG, invite=None, errors={}), 404
    email, errors = found["email"], {}
    known, me = db.get_employer_by_email(email), current_login()
    # Somebody who registered before they were invited, and has no company yet, joins with the account they have.
    state = "new" if not known else "taken" if known["onboarding_complete"] or known.get("owner_id") else \
        "accept" if me and me["id"] == known["id"] else "login"
    if request.method == "POST" and state == "accept":
        db.get_db().table("employers").update({"owner_id": found["employer_id"], "onboarding_complete": True}) \
            .eq("id", known["id"]).execute()
        _used(found)
        flash(f"Welcome to the team of {company['name']}.", "success")
        return redirect(url_for("employer_dashboard"))
    if request.method == "POST" and state == "new":
        errors = employer_auth.create_account(email, request.form.get("password", ""),
                                              request.form.get("password_confirm", ""), owner_id=found["employer_id"])
        if not errors or errors.get("form") == ac.SAME_LOGIN:
            _used(found)
            session.clear()                                 # somebody else may be logged in on this computer
            flash(errors.get("form") or employer_auth.REGISTERED, "success")
            return redirect(url_for("employer.login"))
    return render_template("employer/join.html", cfg=employer_auth.CFG, invite=found, company=company, state=state,
                           errors=errors, token=token), 422 if errors else 200


def _used(invite):
    db.get_db().table(TABLE).delete().eq("id", invite["id"]).execute()
