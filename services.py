"""Outside services JOBFLEX depends on: what each one is for, when it ends or renews, the exact link and what to do.

The list is stored as DATA in public.app_settings (key "admin:services"). Until the admin saves something, DEFAULTS is
shown. It is an admin-only reminder list: nothing here renews, pays or switches anything. Never store passwords here.
"""
import logging
import re
import uuid
from datetime import date, datetime, timezone

import au_time
import settings_store
import validators as v
from db import get_db

log = logging.getLogger(__name__)

KEY = "admin:services"
SOON_DAYS, MAX_SERVICES, MAX_STEPS = 30, 30, 15
LATE, SOON, MISSING, OK, FREE = "late", "soon", "missing", "ok", "free"
STATES = {LATE: "Date passed", SOON: "Due soon", MISSING: "Date missing", OK: "OK", FREE: "Nothing to renew"}
_URL = re.compile(r"https://[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:[/?#][^\s<>\"'\\]*)?")


class ServiceError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def _s(id, name, purpose, plan, link, steps, started="", due="", action="", ends=True, help_link="", checked=True):
    return {"id": id, "name": name, "purpose": purpose, "plan": plan, "link": link, "help_link": help_link, "steps": steps,
            "started": started, "due": due, "action": action, "ends": ends, "checked": checked}


# Dates given by the owner on 27 Dec 2026. checked=False: the admin still has to compare it with the service's own page.
DEFAULTS = [
    _s("azure", "Microsoft Azure", "Runs the website. If it stops, jobflex.com.au is offline.",
       "Free account: 30 days of credit, then pay for what is used",
       "https://portal.azure.com/#view/Microsoft_Azure_Billing/SubscriptionsBladeV2",
       ["Open the link and sign in with the business account.", "Click the JOBFLEX subscription.",
        "On Overview, read the exact end date and correct it here if needed.",
        "Get the owner's OK: after the upgrade Azure charges the card for what is used.",
        "Click Upgrade subscription, add the card, choose the Basic (free) support plan and finish.",
        "Open jobflex.com.au and check that it works."],
       "2026-12-21", "2027-01-20", "Upgrade before this day, or Azure switches the website off",
       help_link="https://learn.microsoft.com/en-us/azure/cost-management-billing/manage/upgrade-azure-subscription"),
    _s("supabase", "Supabase", "Holds the database, sign-ins and resumes.",
       "Free now. Pro is from US$25 a month and adds daily backups",
       "https://supabase.com/dashboard/org/_/billing?panel=subscriptionPlan",
       ["Open the link, sign in with the business account and choose the JOBFLEX organization.",
        "Get the owner's OK for the monthly price.",
        "The plans open. If not, click Change subscription plan under Subscription plan.",
        "Choose Pro, add the card and confirm.", "Open Database, then Backups, the next day: a backup must be listed.",
        "Put the next payment date here."],
       "2026-12-20", "2027-01-20", "Upgrade to Pro. The Free plan has no backups and can pause when nobody uses it",
       help_link="https://supabase.com/docs/guides/platform/billing-on-supabase"),
    _s("domain", "VentraIP: domain jobflex.com.au", "The web address. If it expires, the website and email stop.", "",
       "https://vip.ventraip.com.au/",
       ["Open the link and sign in to VIPcontrol.", "Open Domain Names and click jobflex.com.au.",
        "Read the expiry date and type it here.", "Switch Auto Renew on and check that the saved card is valid."],
       "2026-12-17", "2027-01-17", "Check the expiry date in VIPcontrol, then renew the domain", checked=False, help_link="https://ventraip.com.au/support-centre/"),
    _s("email", "VentraIP: email", "The mailbox that customers write to and that sends the website's emails.", "",
       "https://vip.ventraip.com.au/",
       ["Open the link and sign in to VIPcontrol.", "Open the email service of jobflex.com.au.",
        "Read the renewal date and type it here.", "Check that automatic renewal is on and the saved card is valid."],
       "2026-12-17", "2027-01-17", "Renew the email service", help_link="https://ventraip.com.au/support-centre/"),
    _s("stripe", "Stripe", "Takes card payments from employers.", "No monthly price, a fee for each payment",
       "https://dashboard.stripe.com/settings/payouts",
       ["Open the link to see the bank account and when Stripe pays the money out.",
        "Before the public launch: finish the business details and change from test keys to live keys."],
       "2026-12-21", ends=False,
       help_link="https://docs.stripe.com/get-started/checklist/go-live"),
    _s("cloudflare", "Cloudflare", "Sends visitors of jobflex.com.au to the website and protects it.", "Free plan",
       "https://dash.cloudflare.com/?to=/:account/billing",
       ["Open the link to see the plan and any bills.", "Change DNS records only here, never at VentraIP."],
       "2026-12-21", ends=False),
    _s("google", "Google Cloud", "The \"Continue with Google\" sign-in.", "Free",
       "https://console.cloud.google.com/billing",
       ["Open the link to see bills. Sign-in is free, so there should be none.",
        "Never delete the OAuth client in the jobflex project."], ends=False),
    _s("github", "GitHub", "Keeps the website's code. Merging to main updates the website.", "Free",
       "https://github.com/settings/billing/summary",
       ["Open the link to see the plan and any bills.", "The Actions tab of the repository shows whether the last update worked."], ends=False),
    _s("groq", "Groq", "Answers of the AI chat helper.", "Free, with a daily limit", "https://console.groq.com/settings/billing",
       ["Open the link and sign in.", "Upgrade only if the chat helper often says it is busy."], ends=False),
]


# ------------------------------------------------------------- reading --
def _rows(fresh=False):
    if fresh:                                # the admin page and every save: a database problem must not look like "no list"
        found = get_db().table("app_settings").select("value").eq("key", KEY).limit(1).execute().data or []
        value = found[0].get("value") if found else None
    else:
        value = settings_store.get(KEY)
    rows = value.get("items") if isinstance(value, dict) else None
    return [dict(r) for r in (rows if isinstance(rows, list) else DEFAULTS)]


def _today():
    return datetime.now(au_time.ZONE).date()


def _view(row):
    out = {**row, "days": None, "due_label": "", "started_label": ""}
    if row["started"]:
        out["started_label"] = _label(row["started"])
    if not row["ends"]:
        out["state"] = FREE
    elif not row["due"]:
        out["state"] = MISSING
    else:
        days = (date.fromisoformat(row["due"]) - _today()).days
        out.update(days=days, due_label=_label(row["due"]), state=LATE if days < 0 else SOON if days <= SOON_DAYS else OK)
    return out


def _label(iso):
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}"


def services(fresh=False):
    """Every service, the most urgent first."""
    order = list(STATES)
    return sorted((_view(r) for r in _rows(fresh)), key=lambda r: (order.index(r["state"]), r["due"], r["name"].lower()))


def due():
    """What the dashboard warns about. Never breaks the dashboard."""
    try:
        return [s for s in services() if s["state"] in (LATE, SOON, MISSING)]
    except Exception as exc:
        log.warning("Services list not readable (%s)", type(exc).__name__)
        return []


# -------------------------------------------------------------- saving --
def _text(form, field, label, limit, required=False):
    text = v.clean_text(str(form.get(field) or ""), limit + 1)
    if len(text) > limit:
        raise ServiceError(f"{label}: use at most {limit} characters.", field)
    if required and len(text) < 2:
        raise ServiceError(f"{label} is needed.", field)
    return text


def _date(form, field):
    text = str(form.get(field) or "").strip()
    if not text:
        return ""
    try:
        when = date.fromisoformat(text)
    except ValueError:
        when = None
    if not when or not 2000 <= when.year <= 2100:
        raise ServiceError("Choose a real date.", field)
    return when.isoformat()


def _link(form, field, label, required=False):
    text = str(form.get(field) or "").strip()
    if not text and not required:
        return ""
    if len(text) > 500 or not _URL.fullmatch(text):
        raise ServiceError(f"{label}: paste the full address. It starts with https://", field)
    return text


def validate(form):
    out = {"name": _text(form, "name", "Name", 80, True), "purpose": _text(form, "purpose", "What it is for", 200),
           "plan": _text(form, "plan", "Plan and price", 160), "action": _text(form, "action", "What must be done", 200),
           "link": _link(form, "link", "Link", True), "help_link": _link(form, "help_link", "Help link"),
           "started": _date(form, "started"), "due": _date(form, "due"),
           "ends": form.get("ends") in (True, "1"), "checked": form.get("checked") in (True, "1")}
    if not out["ends"]:
        out["due"] = ""
    if out["started"] and out["due"] and out["due"] < out["started"]:
        raise ServiceError("The end date is before the start date.", "due")
    steps = [v.clean_text(line, 301) for line in str(form.get("steps") or "").splitlines()]
    out["steps"] = [s for s in steps if s]
    if len(out["steps"]) > MAX_STEPS or any(len(s) > 300 for s in out["steps"]):
        raise ServiceError(f"Use at most {MAX_STEPS} steps of 300 characters.", "steps")
    return out


def _store(rows):
    get_db().table("app_settings").upsert({"key": KEY, "value": {"items": rows},
                                           "updated_at": datetime.now(timezone.utc).isoformat()}, on_conflict="key").execute()
    settings_store.forget(KEY)


def create(form):
    new, rows = validate(form), _rows(fresh=True)
    if len(rows) >= MAX_SERVICES:
        raise ServiceError(f"There can be at most {MAX_SERVICES} services.")
    new["id"] = uuid.uuid4().hex[:12]
    _store(rows + [new])
    return new["id"]


def update(service_id, form):
    new, rows = validate(form), _rows(fresh=True)
    if not any(r["id"] == service_id for r in rows):
        return False
    _store([{**new, "id": service_id} if r["id"] == service_id else r for r in rows])
    return True


def delete(service_id):
    rows = _rows(fresh=True)
    left = [r for r in rows if r["id"] != service_id]
    if len(left) == len(rows):
        return False
    _store(left)
    return True
