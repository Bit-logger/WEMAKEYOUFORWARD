"""
Employer authentication and onboarding.

Routes (all under /employer):
    GET/POST  /register        Create an employer account
    GET/POST  /login           Sign in
    POST      /logout          Sign out
    GET/POST  /setup           Company profile (first-time setup and later edits)
    GET/POST  /forgot          Request a password-reset link
    GET/POST  /reset           Choose a new password (opened from the Supabase email)
    GET       /google          Start "Continue with Google"
    GET       /google/callback Finish "Continue with Google"
"""
import os
import secrets
from functools import wraps

from flask import (Blueprint, current_app, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import generate_password_hash

import auth_common as ac
import company_logo
import session_end
import db
import email_change
import two_step
import validators as v
from auth_common import csrf_token, safe_next  # noqa: F401  (csrf_token is exported to templates)

bp = Blueprint("employer", __name__, url_prefix="/employer")


# Text + routing used by the shared templates in templates/auth/
CFG = {
    "bp": "employer",
    "page_label": "Employer",
    "tagline": "Find your next great hire",
    "ask_name": False,
    "register_title": "Create employer account",
    "register_sub": "Join employers around the world hiring great talent.",
    "login_page_title": "Employer login",
    "login_sub": "Sign in to manage your jobs, candidates and company profile.",
    "other_bp": "seeker",
    "other_prompt": "Looking for a job?",
    "other_label": "Create a job seeker account",
    "other_login_label": "Job seeker login",
    # Employer registration uses email/password only; Google is offered on login.
    "show_google_register": False,
}


# ------------------------------------------------------------- helpers --
def current_login():
    """The signed-in person's own row: their email address, password and two-step login. None when signed out."""
    if "employer_login" not in g:
        g.employer_login = db.get_employer(session.get("employer_id"))
        if g.employer_login and not ac.session_is_current(g.employer_login):
            g.employer_login = None
        if g.employer_login is None:
            session.pop("employer_id", None)
    return g.employer_login


def current_employer():
    """The company account this person works for, or None: their own, or the one a colleague invited them to (team.py).
    Jobs, applicants, messages and payments belong to it. Cached for the request."""
    if "employer" not in g:
        me = current_login()
        g.employer = db.get_employer(me["owner_id"]) if me and me.get("owner_id") else me
    return g.employer


def is_owner():
    """This person opened the company account, so they decide about the profile, the team and deleting it."""
    return bool(current_login()) and not current_login().get("owner_id")


def current_company():
    emp = current_employer()
    if not emp:
        return None
    if "company" not in g:
        g.company = db.get_company(emp["id"])
    return g.company


def employer_login_required(view):
    """Require a signed-in employer (company setup may still be incomplete)."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_employer():
            if ac.wants_json():
                return jsonify({"ok": False, "error": "Please log in."}), 401
            flash("Log in to continue.", "info")
            return redirect(url_for("employer.login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def employer_required(view):
    """Require a signed-in employer who has finished company setup."""
    @wraps(view)
    @employer_login_required
    def wrapped(*args, **kwargs):
        if not current_employer()["onboarding_complete"]:
            if ac.wants_json():
                return jsonify({"ok": False, "error": "Complete your company profile first."}), 403
            return redirect(url_for("employer.setup", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapped


def company_email_required(view):
    """Posting and paying for jobs needs a company email. Signing in does too; this also covers people who were
    already signed in when the rule started."""
    @wraps(view)
    @employer_required
    def wrapped(*args, **kwargs):
        if not v.is_company_email(current_employer()["email"]):
            if ac.wants_json():
                return jsonify({"ok": False, "error": v.COMPANY_EMAIL_ERROR}), 403
            flash(v.COMPANY_EMAIL_ERROR, "error")
            return redirect(url_for("employer_dashboard"))
        return view(*args, **kwargs)
    return wrapped


def _start_session(employer_id):
    session.clear()  # new session on login prevents session fixation
    session["employer_id"] = employer_id
    ac.mark_login()
    session.permanent = True
    db.touch_login(employer_id)


def begin_session(emp):
    """The password (or Google) is right. With two-step login the code comes first: see account.login_code."""
    if two_step.enabled(emp):
        two_step.hold("employer", emp["id"])
    else:
        _start_session(emp["id"])


def _after_login(emp, next_url):
    if two_step.waiting("employer"):
        return redirect(url_for("account.login_code", role="employer", next=next_url))
    if not emp["onboarding_complete"] and not (next_url or "").startswith("/employer/team/join/"):
        return redirect(url_for("employer.setup", next=next_url) if next_url else url_for("employer.setup"))
    return redirect(next_url or url_for("employer_dashboard"))


@bp.before_request
def _check_csrf():
    if request.method == "POST" and ac.csrf_failed():
        return ac.csrf_bounce("employer.login")


# ------------------------------------------------------------ register --
def _confirm_link():
    return os.environ.get("SUPABASE_EMPLOYER_CONFIRM_REDIRECT_URL", "").strip() or ac.external_url("employer.login")


def create_account(email, password, again=None, owner_id=None):
    """Create a Supabase Auth employer, who gets a confirmation email. Returns {} or the errors by field.
    again: what was typed as "Confirm password", None when it was not asked for (the JSON API).
    owner_id: the company that invited this person (team.py)."""
    errors = {}
    if err := v.validate_company_email(email):
        errors["email"] = err
    if err := v.validate_new_password(password):
        errors["password"] = err
    v.check_same_password(errors, password, again)
    if errors:
        return errors
    try:
        # Do not create another employer record for an email already registered in the JOBFLEX employer table.
        if db.get_employer_by_email(email):
            return {"email": "An employer account with this email already exists. Log in instead."}
        try:
            result = db.get_auth_client().auth.sign_up({
                "email": email, "password": password,
                "options": {"data": {"role": "employer"}, "email_redirect_to": _confirm_link()}})
            has_login = ac.login_exists(result)
        except Exception as exc:
            if not ac.login_exists(exc=exc):
                raise
            result, has_login = None, True
        if not has_login and not getattr(result, "user", None):
            return {"form": "The account could not be created. Please try again later."}
        # The matching application record lets login identify this account as an employer. Profile details come later.
        db.create_employer(email, password_hash=None, onboarding_complete=bool(owner_id), owner_id=owner_id)
        # A job seeker has this login already: no email is sent and the new password was not saved. Say which one works.
        return {"form": ac.SAME_LOGIN} if has_login else {}
    except Exception:
        current_app.logger.exception("Supabase employer registration failed")
        return {"form": "Registration could not be completed. You may already have an account: try logging in, "
                        "or try again later."}


REGISTERED = "Registration successful. Check your email to confirm your account, then return here and log in."


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_login():
        return _after_login(current_login(), None)
    errors, email = {}, ""
    if request.method == "POST":
        email = v.normalise_email(request.form.get("email"))
        errors = create_account(email, request.form.get("password", ""), request.form.get("password_confirm", ""))
        if not errors:
            flash(REGISTERED, "success")
            return redirect(url_for("employer.login"))
    return render_template("auth/register.html", cfg=CFG, errors=errors, email=email, full_name="",
                           google_enabled=ac.google_configured())


# --------------------------------------------------------------- skip demo --
@bp.route("/skip", methods=["GET", "POST"])
def skip():
    """Testing phase bypass: logs in directly as demo employer without credentials."""
    emp = db.get_employer_by_email(DEMO_EMAIL)
    if not emp or not emp.get("onboarding_complete"):
        eid = seed_demo("EmployerDemo123!")
        emp = db.get_employer(eid)
    if emp:
        _start_session(emp["id"])
        session["demo_role"] = "employer"
        flash("Entered as Employer (Test Demo Mode).", "info")
    return redirect(url_for("employer_dashboard"))


# --------------------------------------------------------------- login --
def sign_in(email, password):
    """Check the password and start the session. Returns (employer or None, errors by field). With two-step login on,
    nobody is signed in yet: two_step.waiting("employer")."""
    errors = {}
    if err := v.validate_company_email(email):
        errors["email"] = err
    if not password:
        errors["password"] = "Enter your password."
    if errors:
        return None, errors
    if ac.is_locked("employer", email):
        return None, {"form": ac.LOCKED}
    try:
        result = db.get_auth_client().auth.sign_in_with_password({"email": email, "password": password})
        if not getattr(result, "user", None):
            return None, {"form": "Incorrect email or password."}
        emp = db.get_employer_by_email(email)
        if not emp:                                 # an address that was changed and confirmed a moment ago
            email_change.settle(email, getattr(result.user, "id", None))
            emp = db.get_employer_by_email(email)
        if not emp:
            return None, {"form": "This is not an employer account. Register as an employer first."}
        ac.clear_failures("employer", email)
        begin_session(emp)
        return emp, {}
    except Exception as exc:
        if ac.service_down(exc):
            current_app.logger.error("Login is not available (%s)", type(exc).__name__)
            return None, {"form": ac.UNAVAILABLE}
        ac.record_failure("employer", email)
        if getattr(exc, "code", None) == "email_not_confirmed":       # only said after a correct password
            ac.resend_confirmation(email, _confirm_link())
            return None, {"form": ac.CONFIRM_FIRST}
        return None, {"form": "Incorrect email or password."}


@bp.route("/login", methods=["GET", "POST"])
def login():
    next_url = safe_next(request.values.get("next"))
    existing_employer = current_login()
    if existing_employer and existing_employer.get("new_email"):      # the link of the confirmation email leads here
        return redirect(url_for("account.settings", role="employer"))
    if existing_employer:
        # Even an already signed-in employer must complete setup before dashboard access.
        return _after_login(existing_employer, next_url)
    errors, email = {}, ""
    if request.method == "POST":
        email = v.normalise_email(request.form.get("email"))
        emp, errors = sign_in(email, request.form.get("password", ""))
        if emp:
            return _after_login(emp, next_url)
    return render_template("auth/login.html", cfg=CFG, errors=errors, email=email, next_url=next_url,
                           google_enabled=ac.google_configured())


@bp.post("/skip")
def skip_login():
    """TEMPORARY: skip login and enter the employer dashboard as the demo employer (remove before launch)."""
    try:
        eid = seed_demo(secrets.token_urlsafe(12) + "7")
    except Exception as exc:  # Supabase not configured / tables missing
        current_app.logger.warning("Employer skip-login failed: %s", exc)
        flash("Skip is unavailable right now.", "error")
        return redirect(url_for("employer.login"))
    _start_session(eid)
    return redirect(url_for("employer_dashboard"))


@bp.post("/logout")
def logout():
    session_end.end()
    flash("You've been signed out.", "info")
    return redirect(url_for("index"))


# --------------------------------------------------------------- setup --
MAX_ABOUT = 1500


@bp.route("/setup", methods=["GET", "POST"])
@employer_login_required
def setup():
    import job_store
    if not is_owner():
        flash("Only the person who opened the company account can change the company profile.", "info")
        return redirect(url_for("employer_dashboard"))
    emp = current_employer()
    existing = db.get_company(emp["id"])
    editing = bool(emp["onboarding_complete"])
    next_url = safe_next(request.values.get("next"))
    errors = {}

    if request.method == "POST":
        form = request.form
        f = {
            "name": v.clean_text(form.get("company_name"), 100),
            "country": form.get("country", "AU"),
            "registered_name": v.clean_text(form.get("registered_name"), 150),
            "is_registered": form.get("is_registered", "yes") == "yes",
            "abn": (v.digits_only(form.get("abn")) if form.get("country", "AU") == "AU" else v.clean_text(form.get("abn"), 40)),
            "contact_first": v.clean_text(form.get("contact_first"), 50),
            "contact_last": v.clean_text(form.get("contact_last"), 50),
            "phone_country": form.get("phone_country", "AU"),
            "phone": form.get("phone", ""),
            "about": v.clean_block(form.get("about"), MAX_ABOUT),
        }
        f["website"], problem = v.clean_website(form.get("website"))
        if problem:
            errors["website"] = problem
        old_logo = (existing or {}).get("logo_path")
        logo = b"" if form.get("remove_logo") else None                    # None: no change
        if (upload := request.files.get("logo")) and upload.filename:
            logo = upload.read(company_logo.MAX_BYTES + 1)
            try:
                company_logo.kind_of(logo)
            except company_logo.LogoError as exc:
                errors["logo"] = str(exc)
        if len(f["name"]) < 2:
            errors["company_name"] = "Enter your company name."
        elif not (existing and db.same_name(existing["name"], f["name"])) and db.company_name_taken(f["name"], emp["id"]):
            errors["company_name"] = "Another employer already uses this company name, or one very like it. Contact us if it is your company."
        if f["country"] not in v.COUNTRY_BY_CODE:
            errors["country"] = "Choose a country."
        if len(f["registered_name"]) < 2:
            errors["registered_name"] = "Enter your registered business name."
        if f["is_registered"] and f["abn"] and f["country"] == "AU" and not v.is_valid_abn(f["abn"]):
            errors["abn"] = "That ABN doesn't look right. Check the 11 digits and try again."
        if not f["is_registered"]:
            f["abn"] = ""
        if not f["contact_first"]:
            errors["contact_first"] = "Enter a first name."
        if not f["contact_last"]:
            errors["contact_last"] = "Enter a last name."
        if f["phone_country"] not in v.COUNTRY_BY_CODE:
            errors["phone"] = "Choose a country code."
        else:
            digits, err = v.normalise_phone(f["phone_country"], f["phone"])
            if err:
                errors["phone"] = err
            f["phone"] = digits

        if not errors and logo is not None:
            try:
                f["logo_path"] = company_logo.save(logo) if logo else None
            except company_logo.LogoError as exc:
                errors["logo"] = str(exc)
        if not errors:
            if existing and existing["name"] != f["name"]:      # before saving: if this fails, saving again repeats it
                import reviews
                initials, color = db.company_look(f["name"])
                job_store.rename_company(emp["id"], existing["name"], {"name": f["name"], "initials": initials, "color": color})
                reviews.rename_company(existing["name"], f["name"])
            complete = db.save_company(emp["id"], {**f, "is_registered": int(f["is_registered"])})
            if logo is not None:                                # the picture that nothing points to any more
                company_logo.remove(old_logo if complete else f["logo_path"])
            job_store.refresh()                                 # the jobs show the logo and the description
            flash("Company profile saved." if editing else "You're all set. Welcome to JOBFLEX.", "success")
            if not complete:
                flash("The logo, description and website can't be saved yet. Please try again later.", "error")
            return redirect(next_url or url_for("employer_dashboard"))
        values = {**f, "phone": form.get("phone", ""), "abn": form.get("abn", "")}
    else:
        values = {
            "name": existing["name"] if existing else "",
            "country": existing["country"] if existing else "AU",
            "registered_name": existing["registered_name"] if existing else "",
            "is_registered": bool(existing["is_registered"]) if existing else True,
            "abn": v.format_abn(existing["abn"]) if existing and existing["abn"] else "",
            "contact_first": existing["contact_first"] if existing else "",
            "contact_last": existing["contact_last"] if existing else "",
            "phone_country": existing["phone_country"] if existing else "AU",
            "phone": existing["phone"] if existing else "",
            "about": (existing or {}).get("about") or "",
            "website": (existing or {}).get("website") or "",
        }
    return render_template("employer/setup.html", errors=errors, values=values, editing=editing, max_about=MAX_ABOUT,
                           logo=(existing or {}).get("logo"), next_url=next_url, countries=v.COUNTRIES)


# ------------------------------------------------------ password reset --
@bp.route("/forgot", methods=["GET", "POST"])
def forgot():
    sent, errors, email = False, {}, ""
    if request.method == "POST":
        email = v.normalise_email(request.form.get("email"))
        if err := v.validate_email(email):
            errors["email"] = err
        else:
            # Employer accounts are provisioned by an administrator; Supabase handles reset email.
            ac.request_password_reset(email, "employer.reset_password")
            sent = True  # same response whether or not the account exists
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
                return redirect(url_for("employer.login"))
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
        return redirect(url_for("employer.login"))
    try:
        target = ac.supabase_google_authorize_url(
            "employer.google_callback", "employer", request.args.get("next")
        )
        return redirect(target)
    except Exception:
        current_app.logger.exception("Could not start Supabase Google OAuth for employer")
        flash("Google sign-in is not available right now. Use your email and password.", "error")
        return redirect(url_for("employer.login"))


@bp.get("/google/callback")
def google_callback():
    next_url = session.pop("supabase_oauth_next", "") or None
    role = session.pop("supabase_oauth_role", None)
    fail = lambda msg: (session.pop("supabase_oauth_verifier", None),
                        flash(msg, "error"), redirect(url_for("employer.login")))[-1]  # noqa: E731

    if request.args.get("error") or request.args.get("error_description"):
        return fail("Google sign-in was cancelled or denied.")
    if role != "employer":
        return fail("Google sign-in session expired. Please try again.")
    code = request.args.get("code", "")
    if not code:
        return fail("Google sign-in failed. Please try again.")
    try:
        user = ac.supabase_exchange_oauth_code(code)
    except Exception:
        current_app.logger.exception("Supabase Google OAuth callback failed for employer")
        return fail("Google sign-in failed. Please try again.")

    email = v.normalise_email(user.get("email"))
    google_sub = ac.google_identity_id(user)
    if not email:
        return fail("Google did not provide an email address.")
    try:
        if not v.is_company_email(email):
            return fail(v.COMPANY_EMAIL_ERROR)
        if not db.get_employer_by_email(email):         # an address that was changed and confirmed a moment ago
            email_change.settle(email, user.get("id"))
        emp = db.get_employer_by_google_sub(google_sub) if google_sub else None
        emp = emp or db.get_employer_by_email(email)
        if emp:
            if google_sub and not emp.get("google_sub"):
                db.update_employer(emp["id"], google_sub=google_sub)
            employer_id = emp["id"]
        else:
            employer_id = db.create_employer(email, google_sub=google_sub, onboarding_complete=False)
        emp = db.get_employer(employer_id)
        begin_session(emp)
        return _after_login(emp, next_url)
    except Exception:
        current_app.logger.exception("Could not map Supabase OAuth user to a JOBFLEX employer")
        return fail("Google authentication succeeded, but JOBFLEX could not load your employer profile. Contact support.")


# ----------------------------------------------------------- demo seed --
DEMO_EMAIL = "demo@northlane.com.au"


def seed_demo(password):
    """Create (or reset) the Northlane Digital demo account used for client demos."""
    emp = db.get_employer_by_email(DEMO_EMAIL)
    if emp:
        db.update_employer(emp["id"], password_hash=generate_password_hash(password))
        return emp["id"]
    employer_id = db.create_employer(DEMO_EMAIL, password_hash=generate_password_hash(password),
                                     is_demo=True)
    db.save_company(employer_id, {
        "name": "Northlane Digital", "country": "AU", "registered_name": "Northlane Digital Pty Ltd",
        "is_registered": 1, "abn": "51824753556", "contact_first": "Sam", "contact_last": "Carter",
        "phone_country": "AU", "phone": "412345678",
    })
    return employer_id
