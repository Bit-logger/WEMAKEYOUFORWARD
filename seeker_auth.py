"""
Job-seeker authentication. Mirrors the employer flow and reuses the same shared templates
(templates/auth/) and helpers (auth_common), so both sides look and behave identically.

Routes (all under /seeker):
    GET/POST  /register       Create a job-seeker account
    GET/POST  /login          Sign in
    POST      /logout         Sign out
    GET/POST  /forgot         Request a password-reset link
    GET/POST  /reset          Choose a new password (opened from the Supabase email)
    GET       /google         Start "Continue with Google"
    GET       /google/callback

Portal pages (profile, applications, resume, matches) live in seeker_portal.py.
"""
import secrets
from functools import wraps

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import generate_password_hash

import auth_common as ac
import session_end
import db
import email_change
import seeker_store as store
import two_step
import validators as v
from auth_common import safe_next

bp = Blueprint("seeker", __name__, url_prefix="/seeker")

CFG = {
    "bp": "seeker",
    "page_label": "Job seeker",
    "tagline": "Your next career awaits",
    "ask_name": True,
    "register_title": "Create your account",
    "register_sub": "Get matched with roles that fit your skills and experience.",
    "login_page_title": "Job seeker login",
    "login_sub": "Sign in to track applications, build your resume and see your best matches.",
    "other_bp": "employer",
    "other_prompt": "Hiring?",
    "other_label": "Create an employer account",
    "other_login_label": "Employer login",
}


# ------------------------------------------------------------- helpers --
def current_seeker():
    """The signed-in seeker row, or None. Cached for the request."""
    if "seeker" not in g:
        g.seeker = store.get_seeker(session.get("seeker_id"))
        if g.seeker and not ac.session_is_current(g.seeker):
            g.seeker = None
        if g.seeker is None:
            session.pop("seeker_id", None)
    return g.seeker


def seeker_required(view):
    """Require a signed-in job seeker (page routes redirect, /api/ routes return JSON errors)."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_seeker():
            if ac.wants_json():
                if session.get("employer_id"):
                    return jsonify({"ok": False, "error": "Employers can't do this. Use a job seeker account."}), 403
                return jsonify({"ok": False, "error": "Please log in."}), 401
            flash("Log in to continue.", "info")
            return redirect(url_for("seeker.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def _start_session(seeker_id):
    session.clear()  # new session on login prevents session fixation (and signs out any employer login)
    session["seeker_id"] = seeker_id
    ac.mark_login()
    session.permanent = True
    store.touch_login(seeker_id)


def begin_session(row):
    """The password (or Google) is right. With two-step login the code comes first: see account.login_code."""
    if two_step.enabled(row):
        two_step.hold("seeker", row["id"])
    else:
        _start_session(row["id"])


def _after_login(row, next_url):
    if two_step.waiting("seeker"):
        return redirect(url_for("account.login_code", role="seeker", next=next_url))
    return redirect(next_url or url_for("seeker_dashboard"))


@bp.before_request
def _check_csrf():
    if request.method == "POST" and ac.csrf_failed():
        return ac.csrf_bounce("seeker.login")


# ------------------------------------------------------------ register --
def create_account(full_name, email, password, again=None):
    """Returns (seeker id or None, signed in, errors by field). Without a session the email must be confirmed first.
    again: what was typed as "Confirm password", None when it was not asked for (the JSON API)."""
    errors = {}
    if len(full_name) < 2:
        errors["full_name"] = "Enter your full name."
    if err := v.validate_new_email(email):
        errors["email"] = err
    if err := v.validate_new_password(password):
        errors["password"] = err
    v.check_same_password(errors, password, again)
    if errors:
        return None, False, errors
    try:
        if store.get_seeker_by_email(email):
            return None, False, {"email": "An account with this email already exists. Log in instead."}
        try:
            result = db.get_auth_client().auth.sign_up({
                "email": email, "password": password,
                "options": {"data": {"full_name": full_name, "role": "seeker"},
                            "email_redirect_to": ac.external_url("seeker.login")}})
            has_login = ac.login_exists(result)
        except Exception as exc:
            if not ac.login_exists(exc=exc):
                raise
            result, has_login = None, True
        if not has_login and not getattr(result, "user", None):
            return None, False, {"form": "The account could not be created. Please try again later."}
        seeker_id = store.create_seeker(email, full_name, password_hash=None)
        if has_login:                   # no email is sent and the new password was not saved: say which one works
            return None, False, {"form": ac.SAME_LOGIN}
        signed_in = bool(getattr(result, "session", None))
        if signed_in:
            _start_session(seeker_id)
        return seeker_id, signed_in, {}
    except Exception:
        current_app.logger.exception("Supabase seeker registration failed")
        return None, False, {"form": "Registration could not be completed. You may already have an account: try "
                                     "logging in, or try again later."}


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_seeker():
        return redirect(url_for("seeker_dashboard"))
    errors, email, full_name = {}, "", ""
    if request.method == "POST":
        full_name = v.clean_text(request.form.get("full_name"), 80)
        email = v.normalise_email(request.form.get("email"))
        _id, signed_in, errors = create_account(full_name, email, request.form.get("password", ""),
                                                 request.form.get("password_confirm", ""))
        if signed_in:
            flash(f"Welcome to JOBFLEX, {full_name.split()[0]}! Complete your profile to unlock job matches.", "success")
            return redirect(url_for("seeker_dashboard"))
        if not errors:
            flash("Registration successful. Check your email to confirm your account, then log in.", "success")
            return redirect(url_for("seeker.login"))
    return render_template("auth/register.html", cfg=CFG, errors=errors, email=email, full_name=full_name,
                           google_enabled=ac.google_configured())


# --------------------------------------------------------------- skip demo --
@bp.route("/skip", methods=["GET", "POST"])
def skip():
    """Testing phase bypass: logs in directly as demo job seeker without credentials."""
    row = store.get_seeker_by_email(DEMO_EMAIL)
    if not row:
        sid = seed_demo("SeekerDemo123!")
        row = store.get_seeker(sid)
    if row:
        _start_session(row["id"])
        session["demo_role"] = "seeker"
        flash("Entered as Job Seeker (Test Demo Mode).", "info")
    return redirect(url_for("seeker_dashboard"))


# --------------------------------------------------------------- login --
def sign_in(email, password):
    """Check the password and start the session. Returns (seeker or None, errors by field). With two-step login on,
    nobody is signed in yet: two_step.waiting("seeker")."""
    errors = {}
    if err := v.validate_email(email):
        errors["email"] = err
    if not password:
        errors["password"] = "Enter your password."
    if errors:
        return None, errors
    if ac.is_locked("seeker", email):
        return None, {"form": ac.LOCKED}
    try:
        result = db.get_auth_client().auth.sign_in_with_password({"email": email, "password": password})
        if not getattr(result, "user", None):
            return None, {"form": "Incorrect email or password."}
        row = store.get_seeker_by_email(email)
        if not row:                                 # an address that was changed and confirmed a moment ago
            email_change.settle(email, getattr(result.user, "id", None))
            row = store.get_seeker_by_email(email)
        if not row:
            return None, {"form": "This is not a job seeker account. Register as a job seeker first."}
        ac.clear_failures("seeker", email)
        begin_session(row)
        return row, {}
    except Exception as exc:
        if ac.service_down(exc):
            current_app.logger.error("Login is not available (%s)", type(exc).__name__)
            return None, {"form": ac.UNAVAILABLE}
        ac.record_failure("seeker", email)
        if getattr(exc, "code", None) == "email_not_confirmed":       # only said after a correct password
            ac.resend_confirmation(email, ac.external_url("seeker.login"))
            return None, {"form": ac.CONFIRM_FIRST}
        return None, {"form": "Incorrect email or password."}


@bp.route("/login", methods=["GET", "POST"])
def login():
    next_url = safe_next(request.values.get("next"))
    if current_seeker():                            # the link of a confirmation email leads here
        return redirect(url_for("account.settings", role="seeker") if current_seeker().get("new_email")
                        else url_for("seeker_dashboard"))
    errors, email = {}, ""
    if request.method == "POST":
        email = v.normalise_email(request.form.get("email"))
        row, errors = sign_in(email, request.form.get("password", ""))
        if row:
            return _after_login(row, next_url)
    return render_template("auth/login.html", cfg=CFG, errors=errors, email=email, next_url=next_url,
                           google_enabled=ac.google_configured())


@bp.post("/skip")
def skip_login():
    """TEMPORARY: skip login and enter the job-seeker dashboard as the demo seeker (remove before launch)."""
    try:
        sid = seed_demo(secrets.token_urlsafe(12) + "7")
    except Exception as exc:  # Supabase not configured / tables missing
        current_app.logger.warning("Seeker skip-login failed: %s", exc)
        flash("Skip is unavailable right now.", "error")
        return redirect(url_for("seeker.login"))
    _start_session(sid)
    return redirect(url_for("seeker_dashboard"))


@bp.post("/logout")
def logout():
    session_end.end()
    flash("You've been signed out.", "info")
    return redirect(url_for("index"))


# ------------------------------------------------------ password reset --
@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    sent, errors, email = False, {}, ""
    if request.method == "POST":
        email = v.normalise_email(request.form.get("email"))
        if err := v.validate_email(email):
            errors["email"] = err
        else:
            # Supabase Auth sends the reset email; keep response generic to prevent email enumeration.
            ac.request_password_reset(email, "seeker.reset_password")
            sent = True
    return render_template("auth/forgot.html", cfg=CFG, sent=sent, errors=errors, email=email)


@bp.route("/reset", methods=["GET", "POST"])
def reset_password():
    """Landing page of the Supabase reset email: choose a new password (see auth_common)."""
    errors, form = {}, request.form
    access_token = form.get("access_token", "").strip()
    token_hash = (form.get("token_hash") or request.args.get("token_hash") or "").strip()
    invalid = bool(request.args.get("error") or request.args.get("error_code"))
    if request.method == "POST" and not invalid:
        password = form.get("password", "")
        if not access_token and not token_hash:
            invalid = True
        elif err := v.validate_new_password(password):
            errors["password"] = err
        elif v.check_same_password(errors, password, form.get("password_confirm", "")):
            pass
        else:
            try:
                ac.complete_password_reset(password, access_token, token_hash)
                session.clear()
                flash("Password updated. Log in with your new password.", "success")
                return redirect(url_for("seeker.login"))
            except ac.ResetLinkExpired:
                invalid = True
            except ac.ResetError as exc:
                errors["password"] = str(exc)
                access_token = exc.access_token or access_token
    return render_template("auth/reset.html", cfg=CFG, invalid=invalid, errors=errors, access_token=access_token,
                           token_hash=token_hash), 400 if invalid else 200


# -------------------------------------------------------------- Google --
@bp.get("/google")
def google_start():
    if not ac.google_configured():
        flash("Google sign-in is not available right now. Use your email and password.", "error")
        return redirect(url_for("seeker.login"))
    try:
        target = ac.supabase_google_authorize_url(
            "seeker.google_callback", "seeker", request.args.get("next")
        )
        return redirect(target)
    except Exception:
        current_app.logger.exception("Could not start Supabase Google OAuth for seeker")
        flash("Google sign-in is not available right now. Use your email and password.", "error")
        return redirect(url_for("seeker.login"))


@bp.get("/google/callback")
def google_callback():
    next_url = session.pop("supabase_oauth_next", "") or None
    role = session.pop("supabase_oauth_role", None)
    fail = lambda msg: (session.pop("supabase_oauth_verifier", None),
                        flash(msg, "error"), redirect(url_for("seeker.login")))[-1]  # noqa: E731

    if request.args.get("error") or request.args.get("error_description"):
        return fail("Google sign-in was cancelled or denied.")
    if role != "seeker":
        return fail("Google sign-in session expired. Please try again.")
    code = request.args.get("code", "")
    if not code:
        return fail("Google sign-in failed. Please try again.")
    try:
        user = ac.supabase_exchange_oauth_code(code)
    except Exception:
        current_app.logger.exception("Supabase Google OAuth callback failed for seeker")
        return fail("Google sign-in failed. Please try again.")

    email = v.normalise_email(user.get("email"))
    user_metadata = user.get("user_metadata") or {}
    full_name = v.clean_text(
        user_metadata.get("full_name") or user_metadata.get("name") or
        user_metadata.get("display_name") or email.split("@")[0], 80
    ) if email else ""
    google_sub = ac.google_identity_id(user)
    if not email:
        return fail("Google did not provide an email address.")
    try:
        if not store.get_seeker_by_email(email):         # an address that was changed and confirmed a moment ago
            email_change.settle(email, user.get("id"))
        row = store.get_seeker_by_google_sub(google_sub) if google_sub else None
        row = row or store.get_seeker_by_email(email)
        if row:
            if google_sub and not row.get("google_sub"):
                store.update_seeker(row["id"], google_sub=google_sub)
            if full_name and not row.get("full_name"):
                store.update_seeker(row["id"], full_name=full_name)
            seeker_id = row["id"]
        else:
            if v.is_throwaway_email(email):
                return fail(v.THROWAWAY_ERROR)
            seeker_id = store.create_seeker(email, full_name, password_hash=None, google_sub=google_sub)
        row = store.get_seeker(seeker_id)
        begin_session(row)
        return _after_login(row, next_url)
    except Exception:
        current_app.logger.exception("Could not map Supabase OAuth user to a JOBFLEX seeker")
        return fail("Google authentication succeeded, but JOBFLEX could not load your job-seeker profile. Contact support.")


# ----------------------------------------------------------- demo seed --
DEMO_EMAIL = "jordan@jobflex-demo.com.au"


def seed_demo(password):
    """Create (or reset) the demo job seeker used for client demos. Must run inside an app context."""
    import data

    row = store.get_seeker_by_email(DEMO_EMAIL)
    if row:
        store.update_seeker(row["id"], password_hash=generate_password_hash(password))
        return row["id"]
    sid = store.create_seeker(DEMO_EMAIL, "Jordan Reyes", password_hash=generate_password_hash(password),
                              is_demo=True)
    store.save_profile_fields(
        sid, headline="Software Developer", phone="412345678", location="Melbourne, VIC",
        education=[{"qualification": "Bachelor of Information Technology", "institution": "RMIT University",
                    "year": "2022"}],
        skills=["Python", "JavaScript", "SQL", "Django", "REST APIs", "Power BI", "Git"],
        interests=["Web applications", "Data"])
    store.save_resume(sid, "modern", "Software developer with a passion for building reliable web applications "
                                     "and turning data into useful products for customers.")
    by_title = {j["title"]: j for j in data.live_jobs()}
    for title, status in (("Frontend Developer", "Applied"), ("Backend Engineer", "Shortlisted"),
                          ("Senior Software Engineer", "Interview")):
        job = by_title.get(title)
        if job:
            store.add_application(sid, job["id"])
            row_app = next(a for a in store.get_applications(sid) if a["job_id"] == job["id"])
            store.get_db().table("applications").update({"status": status, "stage": "New" if status == "Applied" else status}) \
                .eq("id", row_app["id"]).execute()
    for title in ("UX Designer", "Marketing Coordinator"):
        if by_title.get(title):
            store.toggle_saved(sid, by_title[title]["id"])
    return sid
