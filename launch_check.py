"""What this server is still missing before the public launch, for the admin's Services page.

It reads settings and the database and changes nothing. Only the names of settings are shown, never a value.
"""
import os

from flask import request

import auth_common
import payments
from db import get_db, schema_missing

DONE, TODO, ADVICE = "done", "todo", "advice"
STATES = {TODO: "Needed", ADVICE: "Recommended", DONE: "Done"}

# (table, column that the file adds, file): one per database file that the site needs
DATABASE_FILES = [
    ("seeker_interview_plans", "plan", "migration_007"), ("messages", "id", "migration_008_messages_alerts"),
    ("price_plans", "id", "migration_008_admin_control"), ("company_reviews", "id", "migration_009"),
    ("seeker_basic", "seeker_id", "migration_010"), ("seeker_resumes", "content", "migration_012"),
    ("job_orders", "days", "migration_013"),
    ("company_invites", "id", "migration_015"), ("waiting_emails", "id", "migration_016"),
    ("payments", "refund_requested_at", "migration_017")]

# The website can't see these.
BY_HAND = [
    "Supabase: the plan has daily backups, and one was restored into a test project (docs/BACKUP_AND_RESTORE.md).",
    "Supabase, Authentication, Emails: your own mail server is set, and a sign-up and a password email arrived.",
    "Supabase, Authentication: the check for leaked passwords is on.",
    "Stripe: one small real payment and its refund worked.",
    "Test jobs, test companies and test accounts are removed.",
    "A lawyer read the privacy policy and the terms, an accountant read the invoice."]


def _set(*names):
    return [n for n in names if not (os.environ.get(n) or "").strip()]


def _row(name, ok, done, todo, otherwise=TODO):
    return {"name": name, "state": DONE if ok else otherwise, "text": done if ok else todo}


def _missing_files():
    missing = []
    for table, column, file in DATABASE_FILES:
        try:
            get_db().table(table).select(column).limit(1).execute()
        except Exception as exc:
            if not schema_missing(exc):
                raise                       # the database is down: that is not "missing"
            missing.append(file)
    return missing


def rows():
    """The checks, what is needed first."""
    key, mail, files = payments.secret_key(), _set("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD"), _missing_files()
    trial = get_db().table("payments").select("id", count="exact", head=True).like("stripe_session_id", "cs_test_%").execute().count or 0
    base = (os.environ.get("PUBLIC_BASE_URL") or "").strip()
    webhook = "STRIPE_WEBHOOK_SECRET is not set: paid jobs would not go online by themselves." if not payments.webhook_secret() \
        else payments.webhook_problem(base or request.host_url) if payments.enabled() else None
    out = [
        _row("Real payments", key.startswith(("sk_live_", "rk_live_")), "Stripe takes real cards.",
             "Stripe is in test mode: no real money is taken. Put the live key into STRIPE_SECRET_KEY." if payments.enabled()
             else "STRIPE_SECRET_KEY is not set, so employers can't publish jobs."),
        _row("Payment messages from Stripe", not webhook, "The webhook is active and sends every event. A change to live keys needs a new one.",
             webhook),
        _row("Emails", not mail, "The mail server is set. Press the button below to prove that it works.",
             "Nobody gets an email. Not set: " + ", ".join(mail) + "."),
        _row("Database files", not files, "All are installed.", "Run in Supabase: " + ", ".join(files) + "."),
        _row("Testing shortcuts", not auth_common.demo_enabled(), "Off.",
             "On: anybody can skip the login. Remove JOBFLEX_DEMO_MODE."),
        _row("Address in emails", base.startswith("https://"), "Links lead to the real address.",
             "PUBLIC_BASE_URL is not set, so emails have no links."),
        _row("Google may list the site", (os.environ.get("SEARCH_INDEXING") or "").strip() == "1", "Google may show the jobs.",
             "Google is told to stay away. On launch day set SEARCH_INDEXING to 1."),
        _row("Test payments in the lists", not trial, "None.",
             f"{trial} payment{'' if trial == 1 else 's'} with test cards. Remove before the launch, or the sales figures are wrong."),
        _row("Protection by Cloudflare", request.environ.get("jobflex.cloudflare"), "Visitors come through Cloudflare.",
             "Visitors reach the server directly. In Cloudflare first set SSL/TLS to Full (strict), then switch the proxy of the "
             "domain on (orange cloud).", ADVICE),
        _row("Monitoring", not _set("APPLICATIONINSIGHTS_CONNECTION_STRING"), "Errors are recorded in Application Insights.",
             "APPLICATIONINSIGHTS_CONNECTION_STRING is not set: errors are only in the log.", ADVICE),
        _row("Email when errors go up", not _set("ALERT_EMAIL"), "ALERT_EMAIL gets an email after 10 errors within 10 minutes.",
             "ALERT_EMAIL is not set: nobody hears about errors until somebody looks.", ADVICE),
        _row("AI answers", not _set("GROQ_API_KEY"), "The key is set.",
             "GROQ_API_KEY is not set: people get the basic built-in answers.", ADVICE)]
    return sorted(out, key=lambda r: list(STATES).index(r["state"]))
