import click
import os
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

if __name__ == "__main__":
    os.environ.setdefault("JOBFLEX_LOCAL", "1")       # "python app.py": a developer's own computer (auth_common.demo_enabled)

from dotenv import load_dotenv
load_dotenv()

import httpx
from flask import Flask, Response, abort, g, render_template, session, jsonify, request, redirect, url_for, send_file, flash
from markupsafe import Markup, escape
from postgrest.exceptions import APIError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import au_time
import data
import db
import job_store
import account
import api
import auth_common
import billing
import employer_auth
import seeker_auth
import seeker_portal
import chatbot
import client_ip
import cv_files
import encryption
import geo
import inbox
import insights
import job_alerts
import payments
import price_plans
import questions
import reviews
import safe_json
import salary_guide
import admin_auth
import applicant_export
import admin_manage
import admin_records
import admin_routes
import admin_store
import monitoring
import paging
import runtime_config
import services
import settings_store
import site_content
import team
import two_step
import validators as v
import compression
import excel_service
import security
import seeker_store as store
from db import company_key as _slug
from employer_auth import company_email_required, current_company, current_employer, employer_required
from seeker_auth import current_seeker, seeker_required

runtime_config.check()          # production stops here, with a clear message, if a required setting is missing
app = Flask(__name__)
app.json = safe_json.SafeJSON(app)
monitoring.start(app)           # Application Insights; does nothing without a connection string

# --- Security / session config -------------------------------------------------
# Without SECRET_KEY a random key is used: fine locally (everyone is signed out on restart), refused in production.
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Always on in production. SESSION_COOKIE_SECURE=1 or 0 decides for any other server.
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1" or admin_store.is_production(),
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    # Browsers may reuse CSS/JS/images for an hour instead of re-downloading them on every page.
    SEND_FILE_MAX_AGE_DEFAULT=int(os.environ.get("STATIC_MAX_AGE", "3600")),
)
# Trust one proxy hop (Azure App Service, Render, nginx) so https URLs are correct, then replace Cloudflare's own
# address with the visitor's (see client_ip.py). ProxyFix is outermost, so it runs first.
app.wsgi_app = client_ip.ClientIPMiddleware(app.wsgi_app)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

compression.install(app, "/" + admin_auth.url_path())       # first, so that it runs after all the others
db.init_app(app)
security.install_security(app, admin_prefix="/" + admin_auth.url_path())

# First run: copy the sample job board into Supabase so job search has test data (never in production).
if app.config.get("SUPABASE_CONFIGURED") and auth_common.demo_enabled():
    with app.app_context():
        try:
            added = job_store.seed_demo_jobs(data.build_seed_jobs, data.DEMO_REPORTS)
            if added:
                app.logger.warning("Seeded %s sample jobs into Supabase.", added)
        except Exception as exc:  # table missing -> tell the developer what to run
            app.logger.error("Jobs table not ready (%s). Run supabase/migration_002_jobs.sql in Supabase.", exc)
app.register_blueprint(employer_auth.bp)
app.register_blueprint(team.bp)
app.register_blueprint(seeker_auth.bp)
app.register_blueprint(seeker_portal.api_bp)
app.register_blueprint(chatbot.bp)
app.register_blueprint(geo.bp)
app.register_blueprint(payments.bp)
app.register_blueprint(account.bp)
app.register_blueprint(billing.bp)
app.register_blueprint(inbox.bp)
app.register_blueprint(insights.bp)
app.register_blueprint(job_alerts.api_bp)
app.register_blueprint(api.bp)
app.register_blueprint(reviews.bp)


ADMIN_PATH = admin_auth.url_path()      # secret admin URL prefix (see admin_auth.py)
# Admin sign-in (passkey + mandatory TOTP), one-time setup, invitations, devices, admin management, audit.
app.register_blueprint(admin_routes.create_blueprint(ADMIN_PATH))
# Payments, plans, jobs, applications, prices and website texts.
app.register_blueprint(admin_manage.create_blueprint(ADMIN_PATH))

# Permission (and fresh passkey re-check for critical actions) required by each existing /api/admin endpoint.
# Any /api/admin endpoint missing from this map is Super-Admin-only (fail safe).
ADMIN_API_RULES = {
    "api_admin_location_scope": ("settings.manage", True),
    "api_moderate": ("jobs.moderate", False),
    "api_resolve_report": ("jobs.moderate", False),
    "api_admin_delete_application": ("applications.manage", True),
    "api_admin_delete_resume": ("users.manage", True),
    "api_admin_delete_job": ("jobs.delete", True),
    "api_admin_delete_user": ("users.manage", True),
    "api_admin_employer_history": ("users.manage", False),
    "api_admin_message_employer": ("users.manage", False),
    **admin_manage.API_RULES,
}


def current_role():
    role = session.get("demo_role", "guest")
    # Admin needs a real admin login (password + 2FA). It can never be self-assigned or switched on by a demo flag.
    if role == "admin" and not admin_auth.is_admin():
        return "guest"
    return role


PUBLIC_PAGES = {"index", "jobs", "job_details", "companies", "company_jobs", "salary_guide_page", "career_resources",
                "contact", "privacy", "terms", "refunds"}


@app.context_processor
def inject_globals():
    try:
        employer = current_employer()
        seeker_row = None if employer else current_seeker()
    except db.Unavailable:                  # show the page as to a visitor; the person stays signed in
        employer = seeker_row = g.employer = g.seeker = None
    if employer:
        role = "employer"          # a real login always wins over the demo switcher
    elif seeker_row:
        role = "seeker"
    else:
        role = current_role()
        if role in ("employer", "seeker"):
            role = "guest"         # these views can no longer be faked
    me = employer or seeker_row
    employer_plans = price_plans.plans()
    job_plan = payments.package() or data.STANDARD_PACKAGE
    contact_text = site_content.page("contact")
    return {
        "demo_role": role,
        "unread": inbox.unread_counts(role, me["id"]) if me else {"bell": 0, "messages": 0},
        "employer_user": employer_auth.current_login(),     # the person; the company account is employer_company
        "employer_owner": employer_auth.is_owner(),
        "cart_count": job_store.cart_count(employer) if employer else 0,
        "employer_company": current_company(),
        "seeker_user": store.seeker_display(seeker_row) if seeker_row else None,
        "csrf_token": employer_auth.csrf_token,
        "saved_count": len(store.saved_job_ids(seeker_row["id"])) if seeker_row else 0,
        "stripe_enabled": payments.enabled(),
        "job_plans": employer_plans,
        "job_plan": job_plan,                               # the price shown first ("from A$..")
        "job_price": job_plan["price"],
        "max_bulk_jobs": data.MAX_BULK_JOBS,
        "contact_text": contact_text,
        "support_email": contact_text["support_email"],
        "site_text": site_content.page,                     # texts the admin can change
        "announcement": site_content.announcement,
        "demo_enabled": auth_common.demo_enabled(),
        "this_year": datetime.now(au_time.ZONE).year,
        # Only these pages get a search engine description and a public address: the admin address never does.
        "public_page": _public_base() + request.path if request.endpoint in PUBLIC_PAGES else "",
        "public_image": _public_base() + url_for("static", filename="images/jobflex-logo.png"),
    }


app.add_template_filter(price_plans.money, "money")
app.add_template_filter(price_plans.period, "period")
app.add_template_filter(price_plans.split_soon, "split_soon")
app.add_template_filter(au_time.label, "nice_date")
app.add_template_filter(au_time.day, "date_input")
app.add_template_filter(_slug, "company_key")


@app.template_filter("company_mark")
def company_mark(row):
    """What goes into the coloured square of a company or of a job: the company's logo, or else its initials."""
    logo = row.get("company_logo") or row.get("logo")
    if logo:
        return Markup('<img class="jf-logo" src="{}" alt="" loading="lazy">').format(logo)
    return row.get("company_initials") or row.get("initials") or "?"


@app.template_filter("posted_label")
def posted_label(days):
    if days <= 0:
        return "Today"
    if days < 30:
        return f"{days}d ago"
    return f"{days // 30}mo ago"


@app.before_request
def block_cross_site_posts():
    """Defence in depth against CSRF on the JSON API: a browser POST must come from this site.
    (Session cookies are SameSite=Lax too.) The Stripe webhook is server-to-server and signature-verified instead."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.path.startswith("/api/"):
        src = request.headers.get("Origin") or request.headers.get("Referer")
        if src and src != "null":
            from urllib.parse import urlparse
            if urlparse(src).netloc.lower() != request.host.lower():
                return jsonify({"ok": False, "error": "Cross-site request blocked."}), 403


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-XSS-Protection", "1; mode=block")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if request.path.startswith(("/employer", "/dashboard/employer", "/seeker", "/dashboard/seeker")):
        resp.headers["Cache-Control"] = "no-store"  # don't cache account pages (back button after logout)
    if request.path.startswith((f"/{ADMIN_PATH}", "/api/admin/")):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        resp.headers["Referrer-Policy"] = "no-referrer"   # never leak the secret URL to other sites
    return resp


@app.after_request
def send_due_alerts(resp):
    """Daily and weekly job alerts have no scheduler: ordinary page views start the check (see job_alerts.py)."""
    if request.method == "GET" and app.config["SUPABASE_CONFIGURED"] and request.endpoint not in ("static", "healthz"):
        job_alerts.check_soon()
    return resp


# Testing shortcuts. They answer 404 whenever demo mode is off (always in production unless JOBFLEX_DEMO_MODE=1).
DEMO_ENDPOINTS = {"seeker.skip", "seeker.skip_login", "employer.skip", "employer.skip_login",
                  "skip_seeker", "skip_employer", "api_demo_role"}


@app.before_request
def refuse_impossible_values():
    """Values that no page sends and that PostgreSQL answers with an error: huge row numbers and the zero character."""
    if any(isinstance(x, int) and x >= 2 ** 63 for x in (request.view_args or {}).values()):
        abort(404)                              # no row can have this number; PostgreSQL answers it with an error
    if "%00" in request.query_string.decode("latin-1") or "\x00" in request.path:
        abort(400)
    if request.mimetype == "application/x-www-form-urlencoded" and any("\x00" in x for xs in request.form.listvalues() for x in xs):
        abort(400)


@app.before_request
def block_demo_shortcuts():
    if request.endpoint in DEMO_ENDPOINTS and not auth_common.demo_enabled():
        abort(404)


@app.before_request
def guard_admin_area():
    """Admin URL and admin APIs: optional IP allow-list, and non-admins get 404 on every admin API."""
    path = request.path
    if path.startswith((f"/{ADMIN_PATH}", "/api/admin/")) and not admin_auth.ip_allowed():
        abort(404)
    if path.startswith("/api/admin/"):
        admin_auth.require_admin()
        if request.method != "GET":
            payments.guard_json()            # admin actions need the CSRF token as well as the session
        perm, needs_reauth = ADMIN_API_RULES.get(request.endpoint, ("__super_admin__", True))
        allowed = (admin_auth.has_permission(perm) if perm != "__super_admin__"
                   else (admin_auth.current_admin() or {}).get("role") == "super_admin")
        if not allowed:
            admin_auth.audit("permission-denied", status="denied", endpoint=request.endpoint, permission=perm)
            return jsonify({"ok": False, "error": "You do not have permission for this action."}), 403
        if needs_reauth and request.method != "GET" and not admin_auth.reauth_fresh():
            return jsonify({"ok": False, "error": "Confirm it's you with your passkey to continue.",
                            "reauth_required": True}), 401


@app.before_request
def guard_api_changes():
    """Every change through the API: the JSON must be an object, and a signed-in visitor must send the form token.
    Visitors without a login go on to the address itself, which answers 401 or checks the token (log in, register)."""
    if not request.path.startswith("/api/") or not request.endpoint or request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if not isinstance(request.get_json(silent=True), (dict, type(None))):
        abort(400)
    if session.get("seeker_id") or session.get("employer_id"):
        payments.guard_json()


@app.after_request
def audit_admin_api(resp):
    """Every state-changing admin API call is written to the admin audit log (never request bodies)."""
    if request.path.startswith("/api/admin/") and request.method != "GET" and resp.status_code not in (401, 404):
        details = {k: v for k, v in (request.view_args or {}).items()}
        body = request.get_json(silent=True) if request.is_json else None
        if isinstance(body, dict):
            details.update({k: body[k] for k in ("action", "scope") if k in body})
        details.update(g.get("audit_extra") or {})
        admin_auth.audit(f"api:{request.endpoint}", status="success" if resp.status_code < 400 else "failure",
                         http_status=resp.status_code, **details)
    return resp


# -------------------------------------------------------- skip demo routes --
@app.route("/skip-seeker")
@app.route("/seeker/skip")
def skip_seeker():
    return redirect(url_for("seeker.skip"))


@app.route("/skip-employer")
@app.route("/employer/skip")
def skip_employer():
    return redirect(url_for("employer.skip"))


# ---------------------------------------------------------------- health --
@app.get("/healthz")
def healthz():
    """Liveness probe for the host's health check: answers instantly, touches no database or session."""
    resp = jsonify({"ok": True})
    resp.headers["Cache-Control"] = "no-store"
    return resp


_ready = {"at": -1e9, "ok": False}


@app.get("/readyz")
def readyz():
    """Can this server reach the database? For monitoring and the check after a deployment. The answer is reused
    for 5 seconds so the address cannot be used to flood the database. Do NOT use it as Azure's health check path:
    a short database outage would make Azure restart every healthy server (use /healthz there)."""
    if time.monotonic() - _ready["at"] > 5:
        try:
            db.get_db().table("jobs").select("id").limit(1).execute()
            _ready["ok"] = True
        except Exception as exc:
            app.logger.error("Readiness check: database not reachable (%s)", type(exc).__name__)
            _ready["ok"] = False
        _ready["at"] = time.monotonic()
    resp = jsonify({"ok": _ready["ok"]})
    resp.headers["Cache-Control"] = "no-store"
    return resp, 200 if _ready["ok"] else 503


# ---------------------------------------------------------------- pages --
@app.route("/")
def index():
    live = data.live_jobs()
    latest_jobs = sorted(live, key=lambda j: not j["featured"])[:6]       # featured first, then the newest
    categories = {}
    for j in live:
        categories.setdefault(j["industry"], 0)
        categories[j["industry"]] += 1
    return render_template("index.html", latest_jobs=latest_jobs, categories=categories,
                            live_count=len(live), hiring_count=len({_slug(j["company"]) for j in live}),
                            salary_label=data.salary_label)


@app.route("/jobs")
def jobs():
    return render_template(
        "jobs.html",
        first=api.search_jobs(), industry_counts=Counter(j["industry"] for j in data.live_jobs()),
        saved_ids=store.saved_job_ids(current_seeker()["id"]) if current_seeker() else [],
        applied_ids=list(store.applied_job_ids(current_seeker()["id"])) if current_seeker() else [],
        locations=data.LOCATIONS,
        industries=data.INDUSTRIES,
        job_types=data.JOB_TYPES,
        work_modes=data.WORK_MODES,
        experience_levels=data.EXPERIENCE_LEVELS,
        salary_label=data.salary_label,
        searches=job_alerts.for_seeker(current_seeker()["id"])[:3] if current_seeker() else [],
        frequencies=job_alerts.FREQUENCIES,
    )


def _companies(jobs):
    """The companies behind these jobs, most open roles first."""
    found = {}
    for j in jobs:
        item = found.setdefault(_slug(j["company"]), {
            "slug": _slug(j["company"]), "name": j["company"], "initials": j["company_initials"],
            "color": j["company_color"], "industry": j["industry"], "location": j["location"], "jobs": [],
            "logo": "", "about": "", "website": ""})
        for key in ("logo", "about", "website"):
            item[key] = item[key] or j.get(f"company_{key}") or ""
        item["jobs"].append(j)
    for item in found.values():
        item["open_roles"] = len(item["jobs"])
    return sorted(found.values(), key=lambda c: (-c["open_roles"], c["name"].lower()))


def hiring_companies():
    """Companies with at least one live job, most open roles first. Built from real jobs only."""
    return _companies(data.live_jobs())


@app.route("/companies")
def companies():
    return render_template("companies.html", companies=hiring_companies(), ratings=reviews.all_ratings())


@app.route("/companies/<slug>")
def company_jobs(slug):
    company = next((c for c in hiring_companies() if c["slug"] == slug), None)
    shown, me = reviews.published(slug), current_seeker()
    may_review = bool(me and shown is not None and reviews.applied_company(me["id"], slug))
    if not company and (shown or may_review):           # nothing open right now, but its reviews stay
        company = next(iter(_companies(j for j in data.all_jobs() if j["over"]
                                       and _slug(j["company"]) == slug)), None)
    if not company:
        return render_template("404.html"), 404
    return render_template("company_jobs.html", company=company, jobs=[j for j in company["jobs"] if job_store.is_live(j)],
                           salary_label=data.salary_label, reviews=shown, rating=reviews.rating(slug),
                           may_review=may_review, owns_page=bool(current_company() and _slug(current_company()["name"]) == slug),
                           reply_limits=(reviews.MIN_REPLY, reviews.MAX_REPLY), my_review=reviews.own(me["id"], slug) if may_review else None,
                           ratings=reviews.RATINGS, limits=(reviews.MAX_TITLE, reviews.MIN_BODY, reviews.MAX_BODY))


@app.get("/salary-guide")
def salary_guide_page():
    words = v.clean_text(request.args.get("q"), 60)
    chosen = {key: request.args.get(key, "") for key in salary_guide.GROUPS}
    chosen = {key: value if value in salary_guide.GROUPS[key][1] else "" for key, value in chosen.items()}
    return render_template("salary_guide.html", guide=salary_guide.build(words, **chosen), words=words, chosen=chosen,
                           options=salary_guide.GROUPS, min_ads=salary_guide.MIN_ADS)


# ------------------------------------------- legal, contact, search engines --
@app.get("/privacy")
def privacy():
    return render_template("privacy.html")


@app.get("/terms")
def terms():
    return render_template("terms.html")


@app.get("/refund-policy")
def refunds():
    return render_template("refunds.html")


@app.get("/contact")
def contact():
    return render_template("contact.html")


@app.get("/career-resources")
def career_resources():
    return render_template("career_resources.html")


def search_indexing():
    """Google may list the site only after launch, when SEARCH_INDEXING=1 is set. Until then it is a test site."""
    return os.environ.get("SEARCH_INDEXING", "").strip() == "1"


@app.get("/robots.txt")
def robots_txt():
    # Never name the private admin address here: this file is public.
    if search_indexing():
        lines = ["User-agent: *", "Disallow: /api/", "Disallow: /dashboard/", "Disallow: /checkout",
                 "Allow: /", f"Sitemap: {_public_base()}/sitemap.xml"]
    else:
        lines = ["User-agent: *", "Disallow: /"]
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml():
    paths = [url_for(n) for n in ("index", "jobs", "companies", "salary_guide_page", "career_resources", "contact", "privacy", "terms",
                                   "refunds")]
    live = data.live_jobs()
    paths += [url_for("company_jobs", slug=s) for s in sorted({_slug(j["company"]) for j in live})]
    paths += [url_for("job_details", job_id=j["id"]) for j in live]
    base = _public_base()
    urls = "".join(f"<url><loc>{escape(base + p)}</loc></url>" for p in paths[:50000])
    return Response('<?xml version="1.0" encoding="UTF-8"?>'
                    f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                    mimetype="application/xml")


def _public_base():
    return (os.environ.get("PUBLIC_BASE_URL") or request.host_url).strip().rstrip("/")


@app.get("/favicon.ico")
def favicon():
    return app.send_static_file("images/favicon.ico")


@app.route("/jobs/<int:job_id>")
def job_details(job_id):
    job = data.get_job(job_id)
    employer = current_employer()
    if not job:
        return render_template("404.html"), 404
    is_owner = bool(employer and job_store._owns(employer, job))
    me = current_seeker()
    is_saved = bool(me and job_id in store.saved_job_ids(me["id"]))
    has_applied = bool(me and job_id in store.applied_job_ids(me["id"]))
    # A job that is not live is only for the employer who owns it. People who saved it or applied to it keep seeing
    # it after it has ended.
    ended = job["over"] and (is_saved or has_applied)
    if job["over"] and not (is_owner or ended):
        similar = [j for j in data.live_jobs() if j["industry"] == job["industry"]][:3]
        return render_template("job_ended.html", similar=similar, salary_label=data.salary_label), 410
    if job["status"] != "Approved" and not (is_owner or ended):
        return render_template("404.html"), 404
    if job["status"] == "Approved" and not is_owner:
        if insights.first_visit(job_id):
            job_store.add_view(job_id)
        if me:
            insights.remember_view(job_id)
    percent, cv = 0, None
    if me:
        percent = store.profile_completion(me, store.get_profile(me["id"]))[0]
        cv = seeker_portal._saved_cv(me["id"])
    similar = [j for j in data.live_jobs() if j["industry"] == job["industry"] and j["id"] != job_id][:3]
    return render_template("job_details.html", job=job, is_saved=is_saved, has_applied=has_applied,
                           similar=similar, profile_percent=percent, cv=cv, salary_label=data.salary_label,
                           closes=store.format_date(job["closing_date"]),
                           google_job=api.job_posting(job) if job["status"] == "Approved" and not job["is_demo"] else None,
                           rating=reviews.rating(_slug(job["company"])),
                           report_reasons=seeker_portal.REPORT_REASONS)


@app.route("/dashboard/seeker")
@seeker_required
def seeker_dashboard():
    ctx = seeker_portal.portal_context()
    apps = seeker_portal._applications_view(ctx["row"]["id"])
    counts = {st: sum(1 for a in apps if a["status"] == st) for st in store.APPLICATION_STATUSES}
    saved = [j for j in (data.get_job(i) for i in store.saved_job_ids(ctx["row"]["id"])) if j]
    matching_alerts = job_alerts.recent_matches(ctx["row"]["id"])
    return render_template("seeker_dashboard.html", **ctx, applications=apps, status_counts=counts,
                           saved=saved, statuses=store.APPLICATION_STATUSES,
                           insights=insights.for_seeker(ctx["row"]["id"], ctx["profile"], ctx["matches"], saved,
                                                        {a["job_id"] for a in apps}),
                           is_early=insights.is_early, matching_alerts=matching_alerts, interviews=seeker_portal.upcoming_interviews(apps),
                           resume_updated=store.format_date(ctx["resume"]["updated_at"]) if ctx["resume"] else "",
                           salary_label=data.salary_label)


def _bulk_plans():
    return [{"id": p["id"], "name": p["name"], "price": p["price"], "days": p["days"]}
            for p in price_plans.plans()]


@app.route("/dashboard/employer")
@employer_required
def employer_dashboard():
    employer = current_employer()
    my_jobs = sorted(data.jobs_for_employer(employer), key=lambda j: j["posted_days_ago"])
    live_jobs = [j for j in my_jobs if job_store.is_live(j)]
    try:
        my_candidates, applicants_failed = data.candidates_for_employer(employer), False
    except job_store.ApplicantsUnavailable:         # the rest of the dashboard still works
        my_candidates, applicants_failed = [], True
    shortlisted = sum(1 for c in my_candidates if c["stage"] in ("Shortlisted", "Interview", "Offer", "Hired"))
    recent_applicants = sorted(my_candidates, key=lambda c: c["applied_date"], reverse=True)[:5]
    bulk_options = {
        "fields": [{"label": f[0], "key": f[1], "required": f[2], "help": f[4]} for f in excel_service.BULK_FIELDS],
        "industries": data.INDUSTRIES, "job_types": data.JOB_TYPES, "work_modes": data.WORK_MODES,
        "experience_levels": data.EXPERIENCE_LEVELS, "unit_price": payments.job_price(),
        "plans": _bulk_plans(), "currency": data.JOB_POST_CURRENCY, "max_jobs": data.MAX_BULK_JOBS,
        "formats": list(excel_service.ALLOWED_EXTENSIONS), "stripe": payments.enabled(),
        "closing": [d.isoformat() for d in excel_service.closing_limits()],
    }
    jobs_shown, page, pages = paging.page_of(my_jobs)
    return render_template(
        "employer_dashboard.html", company=current_company(), my_jobs=my_jobs, jobs_shown=jobs_shown, page=page, pages=pages,
        active_jobs=len(live_jobs),
        total_views=sum(j.get("views", 0) or 0 for j in my_jobs),
        total_apps=sum(j.get("applications_count", 0) or 0 for j in my_jobs),
        performance=insights.ad_performance(my_jobs), waiting=insights.waiting(my_candidates),
        shortlisted=shortlisted, recent_applicants=recent_applicants, applicants_failed=applicants_failed, bulk_options=bulk_options)


@app.route("/post-job")
@company_email_required
def post_job():
    draft, resend, posted, copied = None, False, False, False
    if request.args.get("job"):                 # edit a draft, a posted ad, or an ad an admin rejected
        draft = job_store.own_editable(current_employer(), request.args["job"])
        if not draft:
            return render_template("404.html"), 404
        resend = draft["status"] == "Rejected" and job_store.is_paid(draft)
        posted = draft["status"] in job_store.POSTED
        first, last = (d.isoformat() for d in excel_service.closing_limits())
        if posted and draft["live_until"]:
            last = max(first, min(last, au_time.day(draft["live_until"])))
        if (resend or posted) and not first <= draft["closing_date"] <= min(last, au_time.day(draft["live_until"]) or last):
            draft["closing_date"] = ""          # the paid days decide
    elif request.args.get("copy"):              # a new job with the text of an old one. Nothing is saved yet
        draft = job_store.own_job(current_employer(), request.args["copy"])
        if not draft:
            return render_template("404.html"), 404
        copied = True
        first, last = (d.isoformat() for d in excel_service.closing_limits())
        if not first <= (draft["closing_date"] or "") <= last:
            draft["closing_date"] = ""
        draft["id"] = None                      # saving it makes a new job
    return render_template("post_job.html", draft=draft and job_store.form_values(draft), resend=resend, posted=posted,
                            copied=copied, industries=data.INDUSTRIES, job_types=data.JOB_TYPES,
                            work_modes=data.WORK_MODES, experience_levels=data.EXPERIENCE_LEVELS,
                            locations=data.LOCATIONS, closing_limits=excel_service.closing_limits(),
                            max_questions=questions.MAX_QUESTIONS)


# --- Worldwide candidate search (employers) -------------------------------------
@app.route("/employer/candidates")
@employer_required
def employer_candidates():
    return render_template("employer_candidates.html", company=current_company(),
                           live_jobs=[j for j in data.jobs_for_employer(current_employer()) if job_store.is_live(j)])


@app.get("/api/employer/candidates")
@employer_required
def api_employer_candidates():
    """Search job seekers in any country by keyword/skill and location (country, state, district, city)."""
    if security.too_often(("candidates", current_employer()["id"]), 60):         # nobody may copy the whole list
        return jsonify({"ok": False, "error": "Too many searches. Please wait a minute."}), 429
    keyword = v.clean_text(request.args.get("q"), 100)
    location = v.clean_text(request.args.get("location"), 160)
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    size = 12
    rows, total = store.search_candidates(keyword, location, limit=size, offset=(page - 1) * size)
    return jsonify({"ok": True, "candidates": rows, "total": total, "page": page, "pages": max(1, -(-total // size))})


@app.route("/pricing")
def pricing():
    """Pricing is only visible after login, inside the respective dashboard."""
    if current_employer():
        return render_template("pricing.html")
    if current_seeker():
        return redirect(url_for("seeker_dashboard"))    # JOBFLEX is free for job seekers
    if current_role() == "admin":
        return render_template("pricing.html")
    return redirect(url_for("employer.login", next=url_for("pricing")))


@app.route("/cart")
@employer_required
def cart():
    return render_template("cart.html", jobs=job_store.unpaid(current_employer()), price=payments.job_price(),
                           cancelled=request.args.get("cancelled") == "1")


@app.route("/checkout")
@employer_required
def checkout():
    employer = current_employer()
    package = payments.package(request.args.get("package")) or payments.package()
    if not package:
        flash("Job posts can't be bought right now. Please try again later.", "error")
        return redirect(url_for("employer_dashboard"))
    job = job_store.get_job(request.args.get("job")) if request.args.get("job") else job_store.latest_draft(employer)
    if job and (job.get("employer_id") != employer["id"] or not job_store.can_pay(job)):
        return render_template("404.html"), 404
    draft = {"job_id": job["id"], "title": job["title"], "renew": job["status"] != "Draft",
             "live_until": job.get("ends_at"), "ended": job.get("ended")} if job else {}
    return render_template("checkout.html", package=package, draft=draft,
                           cancelled=request.args.get("cancelled") == "1")


APPLICANTS_SHOWN = 50       # in each column; "Show more" adds as many again
ADMIN_JOBS_SHOWN = 50       # on the dashboard, waiting jobs first; the Jobs page has all of them


@app.route("/applicants")
@employer_required
def applicants():
    everyone = data.candidates_for_employer(current_employer())
    job = data.get_job(request.args.get("job"))         # set when opened from a notification about one job
    words = v.clean_text(request.args.get("q"), 100)
    mine = job_store.find_applicants(everyone, words, job["id"] if job else None)
    grouped = {s: [c for c in mine if c["stage"] == s] for s in job_store.STAGES}
    raw = request.args.get("show", "")
    show = max(APPLICANTS_SHOWN, int(raw)) if raw.isascii() and raw.isdigit() and len(raw) < 6 else APPLICANTS_SHOWN
    counts = {s: len(people) for s, people in grouped.items()}
    grouped = {s: people[:show] for s, people in grouped.items()}      # the newest of each column
    return render_template("applicants.html", grouped=grouped, counts=counts, stages=job_store.STAGES,
                           candidates=[c for people in grouped.values() for c in people],
                           show_more=show + APPLICANTS_SHOWN if max(counts.values()) > show else 0,
                           words=words, found=len(mine), my_jobs=sorted({(c["job_id"], c["job_title"]) for c in everyone},
                                                                        key=lambda j: j[1].lower()),
                           only_job=job if job and job_store._owns(current_employer(), job) else None)


@app.get("/applicants/export.xlsx")
@employer_required
def export_applicants():
    """The applicants on the board (same search, job and stage) as an Excel file."""
    job, stage = data.get_job(request.args.get("job")), request.args.get("stage", "")
    if request.args.get("job") and not (job and job_store._owns(current_employer(), job)):
        abort(404)
    rows = job_store.find_applicants(data.candidates_for_employer(current_employer()), v.clean_text(request.args.get("q"), 100),
                                     job["id"] if job else None, stage if stage in job_store.STAGES else "")
    resp = send_file(applicant_export.workbook(rows), as_attachment=True, download_name="JOBFLEX applicants.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- Admin dashboard (sign-in lives in admin_routes.py: passkey + mandatory TOTP) ----------
@app.route(f"/{ADMIN_PATH}")
def admin():
    if not admin_auth.is_admin():
        return redirect(url_for("adminauth.login"))
    me = admin_auth.current_admin()
    if not admin_auth.has_permission("dashboard.view", me):
        return render_template("404.html"), 404
    can = lambda perm: admin_auth.has_permission(perm, me)  # noqa: E731
    every_job = [j for j in data.all_jobs() if j["status"] != "Draft"]
    live_jobs = [j for j in every_job if job_store.is_live(j)]
    pending_jobs = [j for j in every_job if j["status"] == "Pending"]
    rejected_jobs = [j for j in every_job if j["status"] == "Rejected"]
    stats = job_store.platform_stats()
    seekers = []
    employers = []
    if can("users.manage"):                 # personal data is only loaded for admins allowed to manage users
        seekers = db.get_db().table("seekers").select("id, email, full_name, created_at").order("created_at", desc=True).limit(20).execute().data or []
        seekers = [encryption.decrypt_row("seekers", r) for r in seekers]
        employers = db.get_db().table("employers").select("id, email, created_at, companies(name, registered_name)").order("created_at", desc=True).limit(100).execute().data or []
        team = {c["id"]: c["owner_id"] for c in job_store.colleagues()}
        companies = admin_records._employers(team.values()) if team else {}
        for e in employers:
            e["team_of"] = companies.get(team.get(e["id"]), {}).get("name")
    return render_template("admin.html", stats=stats, live_jobs=live_jobs,
                            pending_jobs=pending_jobs, rejected_jobs=rejected_jobs,
                            all_jobs=(pending_jobs + [j for j in every_job if j["status"] != "Pending"])[:ADMIN_JOBS_SHOWN],
                            jobs_total=len(every_job),
                            applications_total=sum(j["applications_count"] for j in every_job), reports=job_store.reports(), revenue=stats["revenue_month"],
                            deletions=job_store.deletions(50) if can("audit.view") else [],
                            revenue_trend=job_store.revenue_by_month() if can("payments.view") else [],
                            seekers=seekers, employers=employers,
                            applications=job_store.admin_applications(60) if can("applications.manage") else [],
                            services_due=services.due() if can("services.manage") else [],
                            location_scope=settings_store.location_scope(), location_scopes=settings_store.SCOPES,
                            me=admin_auth.public_admin(me), can=can, admin_base=f"/{ADMIN_PATH}")


@app.post("/api/admin/settings/location-scope")
def api_admin_location_scope():
    """Admin switch: location dropdowns + searches limited to Australia, or open worldwide."""
    admin_auth.require_admin()
    payments.guard_json()
    ok, msg = settings_store.set_location_scope((request.get_json(silent=True) or {}).get("scope"))
    return jsonify({"ok": ok, "message" if ok else "error": msg, "scope": settings_store.location_scope()}), 200 if ok else 400


# What went wrong, what to do next, and if loading the page again can help.
ERROR_PAGES = {
    400: ("This link or form is not complete", "Go back and try again. If you followed a link, open the page from our menu instead.", False),
    403: ("This page is out of date", "You may have been away for a while. Open the page again and repeat the last step.", True),
    405: ("This page can't be opened this way", "Go back and use the button on the page.", False),
    413: ("This file is too large", "Go back and choose a smaller file.", False),
    429: ("Too many tries", "Please wait a minute, then try again.", True),
    500: ("Something went wrong on our side", "We have made a note of it. Please try again. If it happens again, contact us.", True)}


@app.errorhandler(HTTPException)
def http_error(e):
    """A clear page without codes for visitors. The API always answers in JSON, also for errors."""
    down = getattr(e, "original_exception", None)
    if isinstance(down, db.Unavailable):        # the database went away while another error page was being made
        return database_down(down)
    if not request.path.startswith("/api/"):
        if e.response is not None or e.code not in ERROR_PAGES:         # also Flask's own redirects
            return e
        title, text, again = ERROR_PAGES[e.code]
        resp = app.make_response(app.jinja_env.get_template("503.html").render(title=title, text=text, again=again))
        resp.status_code = e.code
        resp.headers["Cache-Control"] = "no-store"
        if getattr(e, "valid_methods", None):
            resp.headers["Allow"] = ", ".join(e.valid_methods)
        return resp
    messages = {400: "The request is not valid.", 403: "This page is out of date. Reload it and try again. (API: send the X-CSRF-Token header.)",
                405: "This address does not accept this method.", 413: "The file or text is too large.",
                415: "Send JSON with the header Content-Type: application/json.",
                429: "Too many requests. Please wait a minute.", 500: "Something went wrong. Please try again."}
    resp = jsonify({"ok": False, "error": messages.get(e.code, e.name)})
    resp.status_code = e.code or 500
    if e.code == 405 and getattr(e, "valid_methods", None):
        resp.headers["Allow"] = ", ".join(e.valid_methods)
    return resp


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Endpoint not found."}), 404
    return render_template("404.html"), 404


@app.errorhandler(db.Unavailable)
@app.errorhandler(httpx.TransportError)
@app.errorhandler(ConnectionError)
@app.errorhandler(TimeoutError)
@app.errorhandler(APIError)
def database_down(exc):
    """"Try again soon" instead of "not found" or an error page. The page uses no account or database data."""
    if not db.service_down(exc):
        raise exc
    app.logger.error("Database not available (%s) on %s", type(exc).__name__, request.endpoint)
    if request.path.startswith("/api/"):
        resp = jsonify({"ok": False, "error": getattr(exc, "message", db.Unavailable.message)})
    else:
        resp = app.make_response(app.jinja_env.get_template("503.html").render())
    resp.status_code = 503
    resp.headers["Retry-After"] = "30"
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --------------------------------------------------------------- API ----
@app.post("/api/demo-role")
def api_demo_role():
    payments.guard_json()
    role = (request.get_json(silent=True) or {}).get("role", "guest")
    if role not in ("guest", "seeker", "admin", "employer"):
        return jsonify({"ok": False}), 400
    # Testing phase: instant seeker/employer demo switching. Admin can never be reached from here, and the reply
    # must not reveal the secret admin URL.
    if role == "admin" and not admin_auth.is_admin():
        return jsonify({"ok": False, "error": "Not available."}), 403
    if role == "seeker":
        row = store.get_seeker_by_email(seeker_auth.DEMO_EMAIL)
        if not row:
            sid = seeker_auth.seed_demo("SeekerDemo123!")
            row = store.get_seeker(sid)
        if row:
            session.clear()
            session["seeker_id"] = row["id"]
            auth_common.mark_login()
            session["demo_role"] = "seeker"
            session.permanent = True
            return jsonify({"ok": True, "role": "seeker", "redirect": url_for("seeker_dashboard")})

    elif role == "employer":
        emp = db.get_employer_by_email(employer_auth.DEMO_EMAIL)
        if not emp or not emp.get("onboarding_complete"):
            eid = employer_auth.seed_demo("EmployerDemo123!")
            emp = db.get_employer(eid)
        if emp:
            session.clear()
            session["employer_id"] = emp["id"]
            auth_common.mark_login()
            session["demo_role"] = "employer"
            session.permanent = True
            return jsonify({"ok": True, "role": "employer", "redirect": url_for("employer_dashboard")})

    elif role == "guest":
        session.clear()
        session["demo_role"] = "guest"
        return jsonify({"ok": True, "role": "guest", "redirect": url_for("index")})

    elif role == "admin":
        session["demo_role"] = "admin"
        return jsonify({"ok": True, "role": "admin", "redirect": url_for("admin")})
    return jsonify({"ok": True, "role": role})


@app.post("/api/post-job")
@company_email_required
def api_post_job():
    payload = request.get_json(silent=True) or {}
    # The same rules as a bulk upload: nothing the employer left out is filled in for them.
    job, issues = excel_service.normalize_job(payload)
    if issues:
        return jsonify({"ok": False, "error": " ".join(issues), "issues": issues}), 400
    row, error = _draft(payload, job)
    if error:
        return error
    if full := job_store.cart_full(current_employer()):
        return jsonify({"ok": False, "error": full}), 409
    return jsonify({"ok": True, "job_id": job_store.create_job(row)}), 201


def _draft(payload, job):
    """(database row of a draft, None), or (None, error response) when the questions for applicants are not valid."""
    row = job_store.draft_row(current_employer(), current_company(), job)
    try:
        asked = questions.clean(payload.get("questions") or [])
    except questions.QuestionError as exc:
        return None, (jsonify({"ok": False, "error": str(exc)}), 400)
    if asked:
        row["questions"] = asked
    return row, None


@app.put("/api/employer/jobs/<int:job_id>")
@company_email_required
def api_edit_draft(job_id):
    """Change a draft or a posted ad (its title, place and industry stay), or correct a rejected ad and send it again."""
    payments.guard_json()
    before = job_store.own_editable(current_employer(), job_id)
    if not before:
        return jsonify({"ok": False, "error": "Draft not found."}), 404
    payload = request.get_json(silent=True) or {}
    if before["status"] in job_store.POSTED:
        payload = {**payload, **{k: before[k] for k in ("title", "location", "industry")}}
    job, issues = excel_service.normalize_job(payload)
    if issues:
        return jsonify({"ok": False, "error": " ".join(issues), "issues": issues}), 400
    row, error = _draft(payload, job)
    if error:
        return error
    if before["questions"]:                             # not sent: keep them; sent empty: remove them
        row.setdefault("questions", [] if "questions" in payload else before["questions"])
    status = job_store.save_edit(current_employer(), before, row)
    if not status:
        return jsonify({"ok": False, "error": "This job is no longer a draft."}), 409
    return jsonify({"ok": True, "job_id": job_id, "status": status})


@app.post("/api/employer/jobs/<int:job_id>/status")
@employer_required
def api_open_or_close_job(job_id):
    """{"open": false}: the job is filled, take the ad offline. {"open": true}: show it again while paid time is left."""
    is_open = (request.get_json(silent=True) or {}).get("open")
    if not isinstance(is_open, bool):
        return jsonify({"ok": False, "error": "Say whether the job is open: true or false."}), 400
    changed = job_store.set_open(current_employer(), job_id, is_open)
    if changed is None:
        return jsonify({"ok": False, "error": "Job not found."}), 404
    if not changed:
        return jsonify({"ok": False, "error": "This job can't be opened again: its paid time is over, or JOBFLEX stopped it."
                        if is_open else "This job is not online."}), 409
    return jsonify({"ok": True})


@app.post("/api/checkout")
@company_email_required
def api_checkout():
    if payments.enabled():
        # Real payments are on: a job can only go live after Stripe confirms payment (payments.fulfill).
        return jsonify({"ok": False, "error": "Payment required.", "stripe": True}), 402
    if not payments.free_publishing():
        return jsonify({"ok": False, "error": payments.UNAVAILABLE}), 503
    payload = request.get_json(silent=True) or {}
    employer = current_employer()
    package, problem = payments.plan_for_checkout(payload)
    if problem:
        return problem
    try:
        wanted = int(payload.get("job_id") or 0)
    except (TypeError, ValueError, OverflowError):
        wanted = 0
    job = job_store.get_job(wanted) if wanted else job_store.latest_draft(employer)
    if not job or job.get("employer_id") != employer["id"] or not job_store.can_pay(job):
        return jsonify({"ok": False, "error": "No draft job to publish."}), 404
    payments.publish_paid_jobs(employer["id"], [job["id"]], package)
    return jsonify({"ok": True, "job_id": job["id"]})


@app.post("/api/applicants/<int:candidate_id>/stage")
@employer_required
def api_move_stage(candidate_id):
    payload = request.get_json(silent=True) or {}
    stage, details, extra = v.text(payload, "stage"), {}, ""
    if stage not in job_store.STAGES:
        return jsonify({"ok": False, "error": "Choose a valid stage: " + ", ".join(job_store.STAGES) + "."}), 400
    if stage == "Interview":
        when, error = _interview_time(payload.get("interview_at"))
        if error:
            return jsonify({"ok": False, "error": error}), 400
        details = {"interview_at": when.isoformat() if when else None,
                   "interview_details": _long_text(payload.get("interview_details"), 1000)}
        extra = f"Time: {_time_label(when, payload.get('timezone'))}." if when else "The time is still to be confirmed."
    elif stage == "Rejected":
        details = {"feedback": _long_text(payload.get("feedback"), 1000)}
        extra = "The employer left feedback for you." if details["feedback"] else ""
    try:
        before = job_store.move_stage(current_employer(), candidate_id, stage, **details)
    except Exception as exc:
        app.logger.error("Applicant %s not moved (%s). Has supabase/migration_008 been run?", candidate_id,
                         type(exc).__name__)
        return jsonify({"ok": False, "error": "This could not be saved right now. Please try again later."}), 503
    if not before:
        return jsonify({"ok": False, "error": "Applicant not found."}), 404
    changed = any((before.get(k) or "") != (value or "") for k, value in details.items())
    if before.get("stage") != stage or changed:
        inbox.stage_changed(before, data.get_job(before["job_id"]), stage, extra)
    return jsonify({"ok": True, "stage": stage, **details})


MAX_NOTE = 2000


@app.post("/api/applicants/<int:candidate_id>/note")
@employer_required
def api_applicant_note(candidate_id):
    """The employer's private note about an applicant. The applicant never sees it."""
    note = (request.get_json(silent=True) or {}).get("note")
    if not isinstance(note, str):
        return jsonify({"ok": False, "error": "Send the note as text."}), 400
    note = note.replace("\r\n", "\n").strip()
    if len(note) > MAX_NOTE:
        return jsonify({"ok": False, "error": f"A note can have up to {MAX_NOTE:,} characters."}), 422
    try:
        saved = job_store.save_note(current_employer(), candidate_id, note)
    except Exception as exc:
        app.logger.error("Note not saved (%s). Has supabase/migration_018 been run?", type(exc).__name__)
        return jsonify({"ok": False, "error": "This could not be saved right now. Please try again later."}), 503
    return (jsonify({"ok": True, "note": note}), 200) if saved else (jsonify({"ok": False, "error": "Applicant not found."}), 404)


def _long_text(value, limit):
    return str(value or "").replace("\r\n", "\n").strip()[:limit]


def _interview_time(value):
    """(time or None, error). The browser sends the chosen local time as UTC."""
    if not value:
        return None, None
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None, "Enter a valid interview date and time."
    if not timedelta(0) < when - datetime.now(timezone.utc) < timedelta(days=366):
        return None, "The interview must be in the future, within one year."
    return when, None


def _time_label(when, zone_name):
    """For emails, in the employer's time zone. Pages show the reader's own local time."""
    try:
        local, name = when.astimezone(ZoneInfo(str(zone_name)[:60])), str(zone_name)[:60]
    except Exception:                       # unknown zone, or no time zone data on this computer
        local, name = when, "UTC"
    return f"{local:%A} {local.day} {local:%B %Y, %H:%M} ({name})"


@app.get("/employer/applicants/<int:application_id>/cv")
@employer_required
def employer_applicant_cv(application_id):
    """CV of someone who applied to one of THIS employer's jobs (anyone else's application answers 404)."""
    application = job_store.applicant_for_employer(current_employer(), application_id)
    try:
        target = cv_files.link(application["seeker_id"]) if application else None
    except cv_files.CVUnavailable as exc:
        flash(str(exc), "error")
        return redirect(url_for("applicants"))
    if not target:
        return render_template("404.html"), 404
    return redirect(target)


def _admin_reason():
    """What the admin wants the employer to know (optional)."""
    body = request.get_json(silent=True)
    return _long_text(body.get("reason"), 300) if isinstance(body, dict) else ""


@app.post("/api/admin/jobs/<int:job_id>/moderate")
def api_moderate(job_id):
    admin_auth.require_admin()
    payments.guard_json()
    action = v.text(request.get_json(silent=True) or {}, "action")
    job = data.get_job(job_id)
    if not job:
        return jsonify({"ok": False}), 404
    mapping = {"approve": "Approved", "reject": "Rejected", "review": "Review", "suspend": "Suspended"}
    if action == "approve" and job["status"] in (job_store.EXPIRED, "Draft"):
        return jsonify({"ok": False, "error": "This job's paid time is over or not paid yet. The employer has to pay "
                                              "for it before it can go live."}), 409
    if action in mapping:
        before = job["status"]
        job_store.set_status(job, mapping[action])
        if mapping[action] != before:
            inbox.job_moderated(job, mapping[action], _admin_reason())
        return jsonify({"ok": True, "status": mapping[action]})
    return jsonify({"ok": False}), 400


@app.post("/api/admin/reports/<int:report_id>/resolve")
def api_resolve_report(report_id):
    admin_auth.require_admin()
    if job_store.resolve_report(report_id):
        return jsonify({"ok": True})
    return jsonify({"ok": False}), 404


@app.route("/interview")
@app.route("/interview-practice")
def top_interview_redirect():
    return redirect(url_for("seeker.interview_practice"))


@app.route("/resume")
def top_resume_redirect():
    return redirect(url_for("seeker.resume"))


@app.route("/alerts")
def top_alerts_redirect():
    return redirect(url_for("seeker.alerts"))


# --- Bulk Job Upload Through Excel --------------------------------------------
@app.get("/employer/jobs/template")
@app.get("/employer/jobs/template.<fmt>")
@employer_required
def download_job_template(fmt="xlsx"):
    """Download the bulk-upload template: xlsx (default), csv, docx (Word, also exportable to PDF) or txt."""
    if fmt not in excel_service.TEMPLATES:
        return render_template("404.html"), 404
    build, mimetype, name = excel_service.TEMPLATES[fmt]
    return send_file(build(), mimetype=mimetype, as_attachment=True, download_name=name)


@app.get("/api/employer/jobs/bulk-fields")
@employer_required
def api_bulk_fields():
    """The field names employers must use when preparing a bulk upload (shown before uploading)."""
    return jsonify({"ok": True, "unit_price": payments.job_price(), "plans": _bulk_plans(),
                    "currency": data.JOB_POST_CURRENCY, "max_jobs": data.MAX_BULK_JOBS, "formats": list(excel_service.ALLOWED_EXTENSIONS),
                    "fields": [{"label": f[0], "key": f[1], "required": f[2], "example": str(f[3]), "help": f[4]}
                               for f in excel_service.BULK_FIELDS]})


@app.post("/api/employer/jobs/parse-excel")       # old name kept for existing clients
@app.post("/api/employer/jobs/parse-upload")
@employer_required
def api_parse_job_excel():
    """Read an uploaded Excel / CSV / Word / PDF / text file and return the jobs found, for review."""
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "No file uploaded."}), 400
    raw = f.stream.read(excel_service.MAX_FILE_BYTES + 1)
    res = excel_service.parse_upload(f.filename, raw)
    return jsonify(res), 200 if res.get("ok") else 400


@app.post("/api/employer/jobs/bulk-upload")
@company_email_required
def api_bulk_upload_jobs():
    """Save the jobs the employer confirmed as unpaid drafts. They go live after /api/payments/bulk-checkout."""
    payments.guard_json()
    payload = request.get_json(silent=True) or {}
    jobs_list = payload.get("jobs")
    if not isinstance(jobs_list, list) or not jobs_list:
        return jsonify({"ok": False, "error": "No jobs provided for upload."}), 400
    res = job_store.bulk_create_jobs(current_employer(), current_company(), jobs_list)
    if res.get("ok"):
        plan = payments.package(payload.get("package")) or payments.package() or data.STANDARD_PACKAGE
        res["unit_price"], res["package"] = plan["price"], plan["id"]
        res["currency"] = data.JOB_POST_CURRENCY
        res["total"] = float(payments.bulk_total(res["created_count"], plan))
    return jsonify(res), 201 if res.get("ok") else 400


# --- Complete Deletion Endpoints ----------------------------------------------
def _delete_confirmed():
    """Deleting an account or a job needs {"confirm": "DELETE"} (typed by the person) and the form token."""
    payments.guard_json()
    body = request.get_json(silent=True)
    return isinstance(body, dict) and body.get("confirm") == "DELETE"


CONFIRM_DELETE = ({"ok": False, "error": "Type DELETE to confirm."}, 400)


@app.post("/api/employer/jobs/<int:job_id>/delete")
@employer_required
def api_delete_employer_job(job_id):
    """Delete an employer's job posting and cascade associated applications."""
    if not _delete_confirmed():
        return CONFIRM_DELETE
    ok, msg = job_store.delete_job(job_id, employer=current_employer(), actor="employer")
    if not ok:
        return jsonify({"ok": False, "error": msg}), 403 if "permission" in msg.lower() else 404
    return jsonify({"ok": True, "message": msg})


@app.post("/api/employer/delete-account")
@employer_required
def api_delete_employer_account():
    """Permanently delete employer account, company, and all jobs."""
    if not _delete_confirmed():
        return CONFIRM_DELETE
    emp = employer_auth.current_login()                 # a colleague deletes only their own access
    company = (current_company() or {}).get("name", "") if employer_auth.is_owner() else "Team member"
    ok, msg = job_store.delete_employer_account(emp["id"])
    if not ok:
        return jsonify({"ok": False, "error": msg}), 500
    job_store.log_deletion("employer", emp["id"], "employer", emp["id"], company)
    session.clear()
    return jsonify({"ok": True, "redirect": url_for("index")})


@app.post("/api/seeker/delete-account")
@seeker_required
def api_delete_seeker_account():
    """Permanently delete seeker account, profile, resumes, and applications."""
    if not _delete_confirmed():
        return CONFIRM_DELETE
    seeker = current_seeker()
    ok = store.delete_seeker_account(seeker["id"])
    if not ok:
        return jsonify({"ok": False, "error": "Failed to delete account."}), 500
    job_store.log_deletion("seeker", seeker["id"], "seeker", seeker["id"])
    session.clear()
    return jsonify({"ok": True, "redirect": url_for("index")})


@app.post("/api/seeker/resume/reset")
@seeker_required
def api_reset_seeker_resume():
    """Clear seeker resume text and reset resume builder."""
    seeker = current_seeker()
    ok = store.reset_resume(seeker["id"])
    return jsonify({"ok": ok})


@app.post("/api/employer/applications/<int:application_id>/delete")
@employer_required
def api_employer_delete_application(application_id):
    """Employer removes an applicant's application from one of THEIR OWN jobs (backend-authorised)."""
    ok, msg = job_store.delete_application(application_id, employer=current_employer())
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg}), 200 if ok else 403


@app.post("/api/admin/applications/<int:application_id>/delete")
def api_admin_delete_application(application_id):
    admin_auth.require_admin()
    ok, msg = job_store.delete_application(application_id, admin=True)
    return jsonify({"ok": ok, "message": msg, "error": None if ok else msg}), 200 if ok else 404


@app.post("/api/admin/users/seeker/<int:user_id>/resume/delete")
def api_admin_delete_resume(user_id):
    """Admin removes a seeker's stored resume content (the uploaded resume text/summary)."""
    admin_auth.require_admin()
    ok = store.reset_resume(user_id)
    if ok:
        job_store.log_deletion("resume", user_id, "admin")
    return jsonify({"ok": ok, "message": "Resume content deleted." if ok else "Failed to delete resume."}), 200 if ok else 500


@app.post("/api/admin/jobs/<int:job_id>/delete")
def api_admin_delete_job(job_id):
    """Admin endpoint to permanently delete any job posting."""
    admin_auth.require_admin()
    job = data.get_job(job_id)
    ok, msg = job_store.delete_job(job_id, actor="admin")
    if ok:
        inbox.job_moderated(job, "Deleted", _admin_reason())
    return jsonify({"ok": ok, "message": msg}), 200 if ok else 404


@app.post("/api/admin/users/<user_type>/<int:user_id>/delete")
def api_admin_delete_user(user_type, user_id):
    """Admin endpoint to delete any seeker or employer account."""
    admin_auth.require_admin()
    company = (db.get_company(user_id) or {}).get("name", "") if user_type == "employer" else ""
    account = {"employer": db.get_employer, "seeker": store.get_seeker}.get(user_type, lambda _: None)(user_id)
    ok, msg = job_store.admin_delete_user(user_type, user_id)
    if ok:
        job_store.log_deletion(user_type, user_id, "admin", detail=company)
        if account and not account.get("is_demo"):        # the notifications are gone with the account: only an email is left
            reason = _admin_reason()
            support = site_content.values("contact")["support_email"]
            auth_common.in_background(
                auth_common.email_with_retry, account["email"], "Your JOBFLEX account was deleted",
                "Hello,\n\nJOBFLEX deleted your " + ("employer account with its jobs and applications." if user_type == "employer"
                                                     else "job seeker account with its profile and applications.")
                + (f"\n\nReason: {reason}" if reason else "") + f"\n\nQuestions? Write to {support}.")
    return jsonify({"ok": ok, "message": msg}), 200 if ok else 400


@app.get("/api/admin/employers/<int:employer_id>/history")
def api_admin_employer_history(employer_id):
    admin_auth.require_admin()
    if not db.get_employer(employer_id):
        return jsonify({"ok": False, "error": "Employer not found."}), 404
    return jsonify({"ok": True, "history": job_store.employer_history(
        employer_id, payments=admin_auth.has_permission("payments.view"))})


@app.post("/api/admin/employers/<int:employer_id>/message")
def api_admin_message_employer(employer_id):
    """A notice from JOBFLEX to one employer: in their notifications and by email."""
    admin_auth.require_admin()
    body = request.get_json(silent=True)
    text = _long_text(body.get("message"), 500) if isinstance(body, dict) else ""
    if not text:
        return jsonify({"ok": False, "error": "Write a message first."}), 422
    if not db.get_employer(employer_id):
        return jsonify({"ok": False, "error": "Employer not found."}), 404
    inbox.notify("employer", employer_id, "admin", "Message from JOBFLEX", text, "/employer/notifications")
    return jsonify({"ok": True}), 201


# ------------------------------------------------------------------ CLI --
@app.cli.command("seed-demo")
def seed_demo_command():
    """Create the demo employer (Northlane Digital) and demo job seeker (Jordan Reyes)."""
    import click
    password = os.environ.get("DEMO_EMPLOYER_PASSWORD") or secrets.token_urlsafe(9) + "7"
    employer_auth.seed_demo(password)
    seeker_auth.seed_demo(password)
    click.echo(f"Demo employer ready:   {employer_auth.DEMO_EMAIL} / {password}")
    click.echo(f"Demo job seeker ready: {seeker_auth.DEMO_EMAIL} / {password}")


@app.cli.command("admin-url")
def admin_url_command():
    """Print the secret admin sign-in URL. Share it only with admins."""
    import click
    base = (os.environ.get("PUBLIC_BASE_URL") or "http://127.0.0.1:5000").rstrip("/")
    click.echo(f"{base}/{ADMIN_PATH}/login")
    if not os.environ.get("ADMIN_URL_PATH") and not os.environ.get("SECRET_KEY"):
        click.echo("WARNING: neither ADMIN_URL_PATH nor SECRET_KEY is set, so this URL changes on every restart.")


def _cli_request_context():
    base = (os.environ.get("PUBLIC_BASE_URL") or "http://localhost:5000").rstrip("/")
    return app.test_request_context("/", base_url=base, environ_base={"REMOTE_ADDR": "cli"})


@app.cli.command("admin-status")
def admin_status_command():
    """Check the admin authentication configuration (store, key, WebAuthn) and whether setup is closed."""
    with _cli_request_context():
        click.echo(f"Admin store backend : {admin_store.backend_name()}  (production={admin_store.is_production()})")
        problems = admin_auth.config_problems()
        for p in problems:
            click.echo(f"PROBLEM: {p}")
        if not problems:
            click.echo("Configuration       : OK")
        try:
            init = admin_auth.init_record()
            click.echo("Initial setup       : " + ("CLOSED (initialized " +
                       time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(init["initialized_at"])) + ")"
                       if init else ("CLOSED (active Super Admin exists)" if admin_auth.is_initialized() else "OPEN")))
            admins = admin_auth.list_admins()
            click.echo(f"Administrators      : {sum(1 for a in admins if a.get('status') == 'active')} active, {len(admins)} total")
        except Exception as exc:
            click.echo(f"Store not reachable : {type(exc).__name__} - admin sign-in fails closed until fixed.")
        click.echo(f"Setup token set     : {admin_auth.setup_token_configured()}")


@app.cli.command("admin-setup-token")
def admin_setup_token_command():
    """Print a new random value for ADMIN_SETUP_TOKEN (store it as an App Service setting, never in git)."""
    click.echo(secrets.token_urlsafe(36))


@app.cli.command("admin-emergency-reset")
@click.option("--email", prompt=True, help="Email of the administrator who lost every passkey AND authenticator")
def admin_emergency_reset_command(email):
    """BREAK-GLASS: reset one admin's passkeys + TOTP and print a 1-hour single-use re-enrollment link.

    Works only from a shell on the server (Render Shell / App Service SSH), protected by the hosting account.
    It never reopens the initial registration and is always written to the audit log."""
    with _cli_request_context():
        target = admin_auth.get_admin_by_email(email)
        if not target or target.get("status") in ("setup_pending",):
            raise click.ClickException("No registered administrator with that email.")
        click.echo(f"About to RESET {target['email']} ({admin_auth.ROLES.get(target.get('role'))}): all passkeys, "
                   "the authenticator secret and recovery codes will be removed.")
        if click.prompt("Type RESET to continue") != "RESET":
            raise click.ClickException("Cancelled.")
        target, token = admin_auth.reset_enrollment(target["id"], "cli-emergency", seconds=3600)
        admin_auth.audit("emergency-reset", email="cli-emergency", target=target["email"])
        admin_auth.notify(target, "Emergency reset of your JOBFLEX admin sign-in",
                          "Your passkeys and authenticator app were reset from the server console.")
        admin_auth.notify_super_admins("JOBFLEX admin emergency reset",
                                       f"An emergency reset was run for {target['email']} from the server console.",
                                       exclude=target["id"])
        click.echo("\nSingle-use re-enrollment link (valid 1 hour - open it on the admin's own device):")
        click.echo(admin_auth.invite_url(token))


@app.cli.command("two-step-off")
@click.option("--email", prompt=True, help="Email of the job seeker or employer who lost their phone AND recovery codes")
def two_step_off_command(email):
    """Turn off two-step login for one person. Check first that they are really the owner of the account."""
    email, found = v.normalise_email(email), False
    with _cli_request_context():
        for role, row in (("seeker", store.get_seeker_by_email(email)), ("employer", db.get_employer_by_email(email))):
            if row and two_step.enabled(row):
                two_step.turn_off(role, row["id"])
                found = True
        if not found:
            raise click.ClickException("No account with this email uses two-step login.")
        db.end_sessions(email)
        auth_common.send_email(email, "Two-step login is off", "Hello,\n\ntwo-step login was turned off for your JOBFLEX "
                               "account by our team, because you asked for it.\n\nIf this was not you, contact us now.")
    click.echo("Two-step login is off. The person can log in with their password.")


# Optional: auto-create the demo employer on boot (handy on hosts with an ephemeral database).
if (os.environ.get("JOBFLEX_SEED_DEMO") == "1" or os.environ.get("NEXORA_SEED_DEMO") == "1") and os.environ.get("DEMO_EMPLOYER_PASSWORD"):
    with app.app_context():
        employer_auth.seed_demo(os.environ["DEMO_EMPLOYER_PASSWORD"])
        seeker_auth.seed_demo(os.environ["DEMO_EMPLOYER_PASSWORD"])


if __name__ == "__main__":
    app.run(debug=True, port=5000)  # nosec B201 - developer's own computer only; servers start with gunicorn
