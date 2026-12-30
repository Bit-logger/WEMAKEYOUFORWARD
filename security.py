"""Additional baseline security controls for JOBFLEX Flask."""
from collections import Counter, defaultdict, deque
from functools import wraps
import os
import secrets
import time
from urllib.parse import quote, urlsplit

from flask import abort, current_app, g, redirect, request, session

_hits = defaultdict(deque)

def too_often(key, limit, seconds=60):
    """Count one use of `key`. True when there were already `limit` uses in the last `seconds` (per server process)."""
    now = time.time()
    q = _hits[key]
    while q and now - q[0] > seconds:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    if len(_hits) > 10000:
        for k in [k for k, times in list(_hits.items()) if not times or now - times[-1] > 3600]:
            _hits.pop(k, None)
    return False


_pages = {"minute": 0, "count": Counter()}
UNLIMITED = ("/static/", "/healthz", "/readyz", "/stripe/webhook")


def _visitors_too_fast():
    """Every address of the site: at most PAGE_RATE_LIMIT_PER_MINUTE requests a minute from one internet address, and half
    of that for one account (per server process). An office or a mobile network shares one internet address, so people who
    are signed in are counted by account only."""
    limit = int(os.getenv("PAGE_RATE_LIMIT_PER_MINUTE", "600"))
    who = next(((role, session[role]) for role in ("seeker_id", "employer_id") if session.get(role)), None)
    minute = int(time.time() // 60)
    if _pages["minute"] != minute:
        _pages.update(minute=minute, count=Counter())
    key = who or request.remote_addr or "unknown"
    _pages["count"][key] += 1
    return _pages["count"][key] > (limit // 2 if who else limit)


def csp_nonce():
    """One random value per page. Inline <script> tags that carry it may run; injected ones can't."""
    if "csp_nonce" not in g:
        g.csp_nonce = secrets.token_urlsafe(18)
    return g.csp_nonce


def _policy(admin):
    # On every page: no inline code without this page's nonce and no onclick="..." attributes.
    script = f"script-src 'self' 'nonce-{csp_nonce()}'"
    if admin:                       # and no other hosts
        connect, frame, form = "", "frame-src 'none'", ""
        ancestors = "frame-ancestors 'none'"
    else:
        script += " https://js.stripe.com"          # the Stripe addresses allow the hosted Checkout redirect
        connect = " https://api.stripe.com"
        frame = "frame-src 'self' https://js.stripe.com https://checkout.stripe.com https://hooks.stripe.com"
        form = " https://checkout.stripe.com"
        ancestors = "frame-ancestors 'self'"
    return "; ".join([
        "default-src 'self'",
        script,
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: blob: https:",
        "connect-src 'self'" + connect,
        frame,
        "form-action 'self'" + form,
        "object-src 'none'",
        "base-uri 'self'",
        ancestors,
    ])


def install_security(app, admin_prefix=None):
    app.jinja_env.globals["csp_nonce"] = csp_nonce

    # Restrict request body size, protect cookies and disable JSON key sorting surprises.
    app.config.setdefault("MAX_CONTENT_LENGTH", 2 * 1024 * 1024)
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("WTF_CSRF_ENABLED", True)

    @app.before_request
    def validate_host_header():
        allowed_str = os.environ.get("ALLOWED_HOSTS", "").strip()
        # Azure's health probe calls the server by its internal address, not by the website's name.
        if not allowed_str or request.path == "/healthz":
            return
        allowed = {h.strip().lower() for h in allowed_str.split(",") if h.strip()}
        host = (request.host or "").strip().lower()
        if any(c in host for c in (";", "@", " ", "\t", "\\")):
            abort(400)
        host_no_port = host.split(":")[0] if ":" in host else host
        if host not in allowed and host_no_port not in allowed:
            abort(400)

    @app.before_request
    def one_address():
        """www.jobflex.com.au -> jobflex.com.au: one address for search engines, logins and passkeys."""
        main = urlsplit(os.environ.get("PUBLIC_BASE_URL", "").strip()).netloc.lower()
        if main and request.host.lower() == "www." + main and request.method in ("GET", "HEAD") \
                and request.path != "/healthz":
            query = request.query_string.decode("latin-1")
            return redirect(f"https://{main}{quote(request.path)}{'?' + query if query else ''}", 301)

    @app.before_request
    def refuse_cross_site_changes():
        """No other website may change anything here. Second layer behind the SameSite cookies and form tokens; it
        also covers the JSON addresses. Browsers always send this header; servers (Stripe webhook) never do."""
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)

    @app.before_request
    def basic_rate_limit():
        path = request.path.lower()
        if not path.startswith(UNLIMITED) and _visitors_too_fast():
            abort(429)
        # Much stricter, per internet address: sign in / register / password reset / admin sign-in.
        if request.method == "POST" and (
                path.endswith(("/login", "/login/code", "/register", "/forgot", "/verify")) or "/reset" in path
                or path.startswith(("/auth", "/api/auth"))):
            if too_often((request.remote_addr or "unknown", path), int(os.getenv("AUTH_RATE_LIMIT_PER_MINUTE", "20"))):
                abort(429)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        admin = bool(admin_prefix) and (request.path == admin_prefix or request.path.startswith(admin_prefix + "/"))
        response.headers.setdefault("Content-Security-Policy", _policy(admin))
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return response
