"""
Role-agnostic authentication helpers shared by the employer and job-seeker flows:
CSRF, safe redirects, login rate-limiting, reset tokens, email sending and Google OAuth.
"""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from flask import current_app, flash, has_app_context, has_request_context, redirect, request, session, url_for
from werkzeug.security import generate_password_hash

import db
import login_throttle
import session_end

# ------------------------------------------------------------------ CSRF --
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def csrf_failed():
    """True when a POST form is missing/has a wrong CSRF token."""
    sent = request.form.get("csrf_token", "")
    return not sent or not hmac.compare_digest(sent, session.get("_csrf", ""))


def csrf_bounce(fallback_endpoint):
    flash("Your session expired. Please try again.", "error")
    came_from = urllib.parse.urlsplit(request.referrer or "")
    back = request.referrer if came_from.netloc == request.host else None       # never to another website
    return redirect(back or url_for(fallback_endpoint))


# -------------------------------------------------------------- redirects --
def safe_next(target):
    """Only allow same-site relative redirects (blocks open-redirect attacks)."""
    if isinstance(target, str) and re.fullmatch(r"/(?!/)[^\\\x00-\x1f\x7f]*", target):     # browsers skip tabs and line breaks
        return target
    return None


def wants_json():
    return request.path.startswith("/api/")


# ------------------------------------------------------------- demo mode --
def demo_enabled():
    """Testing shortcuts: skip login, role switcher, demo accounts and sample data.
    JOBFLEX_DEMO_MODE=1 / 0 forces them on / off. Otherwise they are on only on a developer's own computer, that is
    when the site was started with "python app.py" or "flask run", never on a web server that lacks its settings."""
    flag = os.environ.get("JOBFLEX_DEMO_MODE", "").strip()
    if flag in ("0", "1"):
        return flag == "1"
    import admin_store
    local = os.environ.get("JOBFLEX_LOCAL") == "1" or os.environ.get("FLASK_RUN_FROM_CLI") == "true"
    return local and not admin_store.is_production()


# --------------------------------------------------------- login throttling --
# Counted in the database so every server instance sees the same total (see login_throttle.py).
log = logging.getLogger(__name__)
MAX_FAILED_LOGINS = login_throttle.MAX_FAILED
LOCKED = "Too many failed attempts. Try again in 15 minutes or reset your password."
LOCKOUT_SECONDS = login_throttle.LOCKOUT_SECONDS
# Used to spend the same time hashing when an email doesn't exist (prevents timing leaks).
DUMMY_HASH = generate_password_hash("jobflex-dummy-password")
failed_logins = login_throttle.memory        # this process's copy; also the fallback if the table is missing


MAX_FAILED_ANYWHERE = 20                     # wrong passwords for one account from all internet addresses together


def _lock_keys(scope, email):
    """(this visitor's tries for this account, everybody's tries for this account)"""
    return f"{scope}|{request.remote_addr}|{email}", f"{scope}|anywhere|{email}"


def is_locked(scope, email):
    mine, everybody = _lock_keys(scope, email)
    return login_throttle.is_locked(mine) or login_throttle.is_locked(everybody, MAX_FAILED_ANYWHERE)


def record_failure(scope, email):
    for key in _lock_keys(scope, email):
        login_throttle.record_failure(key)


def clear_failures(scope, email, everybody=False):
    """After a correct password only this visitor's count is cleared: somebody else may still be guessing."""
    for key in _lock_keys(scope, email)[:2 if everybody else 1]:
        login_throttle.clear(key)


# ------------------------------------------------------- forgot password --
# Passwords live in Supabase Auth. Supabase emails the link; it opens <role>.reset_password, which receives either
#   #access_token=...      Supabase's standard email template (the page's script moves it into the form), or
#   ?token_hash=...        a custom template linking straight to the page (safer against email link scanners).
# Both work when the email is opened on a different device from the one that asked for it.
class ResetError(Exception):
    """Message is safe to show to the visitor. access_token lets them try again (a token_hash works only once)."""

    def __init__(self, message, access_token=""):
        super().__init__(message)
        self.access_token = access_token


class ResetLinkExpired(ResetError):
    pass


def external_url(endpoint, **values):
    """Absolute link for emails. Uses PUBLIC_BASE_URL so a forged Host header can never end up in an email."""
    base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return base + url_for(endpoint, **values) if base else url_for(endpoint, _external=True, **values)


def public_base():
    """Start of absolute links in emails to OTHER people (no "/" at the end). In production only PUBLIC_BASE_URL is
    used: a visitor with a forged Host header must never decide where someone else's email points."""
    import admin_store
    base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    return base or (request.host_url.rstrip("/") if has_request_context() and not admin_store.is_production() else "")


# Emails and alerts are sent after the page has been answered, so a slow mail server never slows down a visitor.
_background = ThreadPoolExecutor(max_workers=2, thread_name_prefix="background")


def in_background(work, *args):
    """Never raises: the caller (for example a confirmed payment) must not fail because of an email."""
    if not has_app_context():
        logging.getLogger(__name__).error("Background task %s skipped: no application context", work.__name__)
        return
    app = current_app._get_current_object()

    def run():
        with app.app_context():
            try:
                work(*args)
            except Exception as exc:        # details could contain addresses, so only the type is logged
                app.logger.error("Background task %s failed (%s)", work.__name__, type(exc).__name__)

    _background.submit(run)


def _auth_api(method, path, body, access_token=None):
    url, key = _supabase_public_config()
    headers = {"apikey": key, "Content-Type": "application/json", "Accept": "application/json"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return _http_json(urllib.request.Request(f"{url}/auth/v1/{path}", data=json.dumps(body).encode("utf-8"),
                                             headers=headers, method=method))


def request_password_reset(email, endpoint):
    """Ask Supabase to email a reset link. Never tells the caller whether the account exists."""
    target = os.environ.get("SUPABASE_PASSWORD_RESET_REDIRECT_URL", "").strip() or external_url(endpoint)
    try:
        _auth_api("POST", "recover?" + urllib.parse.urlencode({"redirect_to": target}), {"email": email})
    except Exception as exc:
        current_app.logger.error("Supabase password reset request failed (%s %s)", type(exc).__name__,
                                 getattr(exc, "code", ""))


UNAVAILABLE = "Login is not available right now. Please try again in a few minutes."
SAME_LOGIN = ("This email already has a JOBFLEX password. Your account is ready: log in with that password, or choose "
              "\u201cForgot password?\u201d to set a new one.")


service_down = db.service_down          # not a wrong password, so it must not lock the person out


def login_exists(result=None, exc=None):
    """Supabase's two ways to say that this email has a login already, for example as the other account type."""
    if exc is not None:
        return getattr(exc, "code", None) in ("user_already_exists", "email_exists")
    return getattr(getattr(result, "user", None), "identities", None) == []


CONFIRM_FIRST = "Confirm your email address first. We have sent you a new link: open it, then log in here."


def resend_confirmation(email, link):
    """Send the confirmation email again. Supabase limits how often; a refusal must not break the login page."""
    import db
    try:
        db.get_auth_client().auth.resend({"type": "signup", "email": email, "options": {"email_redirect_to": link}})
    except Exception as exc:
        log.info("Confirmation email not sent again (%s)", type(exc).__name__)


def complete_password_reset(password, access_token="", token_hash=""):
    """Save the new password in Supabase Auth. Returns the account's email address; raises ResetError."""
    try:
        if not access_token:
            access_token = _auth_api("POST", "verify", {"type": "recovery", "token_hash": token_hash})["access_token"]
        user = _auth_api("PUT", "user", {"password": password}, access_token)
    except urllib.error.HTTPError as exc:
        try:
            code = json.loads(exc.read().decode("utf-8", errors="replace")).get("error_code", "")
        except (ValueError, AttributeError):
            code = ""
        if code == "same_password":
            raise ResetError("Choose a password you haven't used here before.", access_token) from None
        if code == "weak_password":
            raise ResetError("That password is too easy to guess. Choose a stronger one.", access_token) from None
        if exc.code in (400, 401, 403, 404, 422):
            raise ResetLinkExpired("This link has expired.") from None
        raise ResetError("We couldn't update your password right now. Please try again.", access_token) from None
    except Exception as exc:
        current_app.logger.error("Password reset could not be completed (%s)", type(exc).__name__)
        raise ResetError("We couldn't update your password right now. Please try again.", access_token) from None
    email = (user.get("email") or "").strip().lower()
    db.end_sessions(email)                          # whoever was signed in with the old password is signed out
    for scope in ("seeker", "employer"):
        clear_failures(scope, email, everybody=True)
    return email


# ------------------------------------------------------- session validity --
def mark_login():
    session["auth_at"] = time.time()
    session_end.start()


def session_is_current(row):
    """False when this login was ended with "Log out", or is older than the account's last password reset."""
    if session_end.is_ended():
        return False
    valid_after = (row or {}).get("sessions_valid_after")
    if not valid_after:
        return True
    try:
        limit = datetime.fromisoformat(str(valid_after).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return True
    return session.get("auth_at", 0) >= limit - 5      # servers' clocks can differ by a moment


# Why an email was not sent
MAIL_OFF = "The mail server is not set (SMTP_HOST)."
MAIL_LOGIN = "The mail server refused the user name or password (SMTP_USER, SMTP_PASSWORD)."
MAIL_REFUSED = "The mail server refused this email. Check that MAIL_FROM is an address it may send from."
MAIL_DOWN = "The mail server did not answer. Check SMTP_HOST and SMTP_PORT, or try again later."


def _mail_error(exc):
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [code for code, _text in exc.recipients.values()]
    else:
        codes = [getattr(exc, "smtp_code", 0)]
    if not any(500 <= code < 600 for code in codes):
        return MAIL_DOWN                                       # no connection, or "not now": worth another try
    return MAIL_LOGIN if isinstance(exc, smtplib.SMTPAuthenticationError) else MAIL_REFUSED


RETRY_AFTER = (1, 15, 60, 240, 720)             # minutes until the next try; after the last one the email is given up


def _in(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def email_with_retry(to, subject, body, waits=(60, 900)):
    """For in_background(). When the mail server does not answer, the email waits in the database (migration_016), so
    that a restart does not lose it; send_waiting_emails() tries again. Without that table: again after 1 and 15 minutes."""
    if send_email(to, subject, body) != MAIL_DOWN or not waits:
        return
    try:
        db.get_db().table("waiting_emails").insert(db.enc.encrypt_row("waiting_emails", {
            "to_address": to, "subject": subject, "body": body, "next_try": _in(RETRY_AFTER[0])})).execute()
        return
    except Exception as exc:
        log.warning("An email waits in this process only (%s). Run supabase/migration_016_waiting_emails.sql.", type(exc).__name__)
    app = current_app._get_current_object()

    def again():
        with app.app_context():
            in_background(email_with_retry, to, subject, body, waits[1:])
    timer = threading.Timer(waits[0], again)                   # waiting must not occupy a background worker
    timer.daemon = True
    timer.start()


def send_waiting_emails():
    """Try the waiting emails that are due. Safe on several servers: only the one that moves next_try sends the email."""
    def table():
        return db.get_db().table("waiting_emails")
    try:
        due = table().select("*").lt("next_try", _in(0)).order("next_try").limit(50).execute().data or []
    except Exception as exc:
        if not db.schema_missing(exc):
            log.warning("Waiting emails not read (%s)", type(exc).__name__)
        return
    for row in due:
        last = row["tries"] >= len(RETRY_AFTER)
        mine = table().update({"tries": row["tries"] + 1, "next_try": _in(RETRY_AFTER[min(row["tries"], len(RETRY_AFTER) - 1)])}) \
            .eq("id", row["id"]).eq("tries", row["tries"]).execute().data
        if not mine:
            continue                                        # another server has it
        mail = db.enc.decrypt_row("waiting_emails", row)
        if send_email(mail["to_address"], mail["subject"], mail["body"]) != MAIL_DOWN or last:
            if last:
                log.error("An email is given up after %s tries", row["tries"] + 1)
            table().delete().eq("id", row["id"]).execute()


def send_email(to, subject, body):
    """None when the mail server took the email, else the reason why not (one of the MAIL_ texts)."""
    host = os.environ.get("SMTP_HOST")
    if not host:
        # Never log the address or the text: these emails can contain sign-in links.
        current_app.logger.warning("SMTP is not configured: an email was not sent (%s).", subject)
        return MAIL_OFF
    msg = EmailMessage()
    msg["From"] = os.environ.get("MAIL_FROM", "JOBFLEX <no-reply@jobflex.com.au>")
    msg["To"] = to
    msg["Subject"] = " ".join(subject.split())      # a line break would add its own email headers
    msg.set_content(body)
    try:
        port, security = smtp_settings()
        context = ssl.create_default_context()      # checks the server's certificate
        if security == "ssl":
            smtp = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
        else:
            smtp = smtplib.SMTP(host, port, timeout=10)
        with smtp:
            if security == "starttls":
                smtp.starttls(context=context)
            if os.environ.get("SMTP_USER"):
                smtp.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
            smtp.send_message(msg)
    except Exception as exc:  # never reveal mail failures to the visitor
        current_app.logger.exception("Failed to send an email (%s)", subject)
        return _mail_error(exc)


def smtp_settings():
    """(port, security) for outgoing mail.

    SMTP_SECURITY may be "ssl" (implicit TLS, usually port 465), "starttls"
    (usually 587) or empty: then port 465 means ssl and any other port starttls.
    Plain unencrypted SMTP is not offered, so passwords never cross the network in clear.
    """
    port = int(os.environ.get("SMTP_PORT") or "587")
    security = (os.environ.get("SMTP_SECURITY") or "").strip().lower()
    if security not in ("ssl", "starttls"):
        security = "ssl" if port == 465 else "starttls"
    return port, security


# -------------------------------------------------------- Supabase Google OAuth --
# OAuth is handled by Supabase Auth. Google Client ID/Secret belong in the
# Supabase dashboard, not in this Flask application's environment.
import base64


def google_configured():
    """True when the app has the public Supabase settings needed to start OAuth."""
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_ANON_KEY") or
           os.environ.get("SUPABASE_PUBLISHABLE_KEY") or "").strip()
    return bool(url and key and "YOUR_PROJECT_REF" not in url and
                "REPLACE_WITH" not in key and not key.startswith("sb_secret_"))


def _supabase_public_config():
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_ANON_KEY") or
           os.environ.get("SUPABASE_PUBLISHABLE_KEY") or "").strip()
    if not url or not key or "YOUR_PROJECT_REF" in url or "REPLACE_WITH" in key:
        raise RuntimeError(
            "Supabase Google OAuth is not configured. Set SUPABASE_URL and "
            "SUPABASE_ANON_KEY (or SUPABASE_PUBLISHABLE_KEY) in .env."
        )
    if key.startswith("sb_secret_"):
        raise RuntimeError("Use the public Supabase anon/publishable key for Auth, not a secret key.")
    return url, key


def supabase_google_authorize_url(callback_endpoint, role, next_url=None):
    """Create a Supabase-hosted Google OAuth URL using PKCE and store verifier in session."""
    url, _key = _supabase_public_config()
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    callback_url = url_for(callback_endpoint, _external=True)      # must be the host that holds this session
    session["supabase_oauth_verifier"] = verifier
    session["supabase_oauth_role"] = role
    session["supabase_oauth_next"] = safe_next(next_url) or ""
    params = {
        "provider": "google",
        "redirect_to": callback_url,
        "code_challenge": challenge,
        "code_challenge_method": "s256",
    }
    return f"{url}/auth/v1/authorize?{urllib.parse.urlencode(params)}"


def supabase_exchange_oauth_code(code):
    """Exchange the code returned by Supabase for a Supabase Auth user/session."""
    url, key = _supabase_public_config()
    verifier = session.get("supabase_oauth_verifier")
    if not verifier or not code:
        raise ValueError("OAuth session expired. Start Google sign-in again.")
    # Supabase GoTrue's PKCE exchange expects a JSON body, not form-encoded data.
    payload = json.dumps({
        "auth_code": code,
        "code_verifier": verifier,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{url}/auth/v1/token?grant_type=pkce",
        data=payload,
        headers={
            "apikey": key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        result = _http_json(req)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Supabase OAuth code exchange failed (HTTP {exc.code})") from None
    user = result.get("user")
    if not isinstance(user, dict) or not user.get("email"):
        raise ValueError("Supabase did not return a user with an email address.")
    # Clear the PKCE verifier after a successful exchange; callback consumes role/next too.
    session.pop("supabase_oauth_verifier", None)
    return user


def google_identity_id(user):
    """Return the Google provider subject when Supabase includes it."""
    for identity in (user.get("identities") or []):
        if identity.get("provider") == "google":
            data = identity.get("identity_data") or {}
            return identity.get("provider_id") or data.get("sub") or identity.get("id")
    return None


def _http_json(req):
    with urllib.request.urlopen(req, timeout=20) as resp:  # nosec B310 - address is SUPABASE_URL, set by the operator
        return json.loads(resp.read().decode("utf-8") or "{}")
