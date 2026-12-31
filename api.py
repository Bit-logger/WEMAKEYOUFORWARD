"""JSON API: the same functions the website uses, so a request in Postman does exactly what the page does.

GET /api/session gives the token that every POST/PUT needs in the X-CSRF-Token header. Signing in starts a new
session, so the answer to a login contains a new token. Creating something answers 201; errors are JSON with "error".
"""
from flask import Blueprint, jsonify, request
from markupsafe import escape

import account
import auth_common
import data
import employer_auth
import inbox
import job_alerts
import job_store
import paging
import payments
import seeker_auth
import resume_builder
import role_skills
import seeker_portal
import session_end
import seeker_store as store
import two_step
import validators as v
from employer_auth import current_company, current_employer, current_login, employer_required
from seeker_auth import current_seeker, seeker_required

bp = Blueprint("api", __name__, url_prefix="/api")

# What a list of jobs shows. The rest (texts, view counts, internal ids) stays on the server.
LIST_FIELDS = ("id", "title", "company", "company_initials", "company_color", "location", "type", "mode", "experience",
               "industry", "salary_min", "salary_max", "tags", "featured", "urgent", "posted_days_ago")
DETAIL_FIELDS = LIST_FIELDS + ("closing_date", "about_role", "responsibilities", "requirements", "benefits")


def list_view(job):
    return {**{k: job[k] for k in LIST_FIELDS}, "company_logo": job.get("company_logo") or ""}


GOOGLE_TYPES = {"Full-time": "FULL_TIME", "Part-time": "PART_TIME", "Contract": "CONTRACTOR", "Casual": "PART_TIME",
                "Internship": "INTERN"}


def job_posting(job):
    """A live job in the form Google's job search reads (schema.org JobPosting). Unknown values are left out."""
    place = [p.strip() for p in job["location"].split(",") if p.strip()]
    address = {"@type": "PostalAddress", "addressLocality": place[0]} if place else None
    if len(place) > 1:
        address["addressCountry"] = place[-1]
    if len(place) > 2:
        address["addressRegion"] = place[-2]
    texts = [("", [job["about_role"]]), ("Responsibilities", job["responsibilities"]), ("Requirements", job["requirements"]),
             ("Benefits", job["benefits"])]
    html = "".join((f"<h3>{name}</h3>" if name else "") + "".join(f"<p>{escape(x)}</p>" for x in lines)
                   for name, lines in texts if any(lines))
    out = {"@context": "https://schema.org/", "@type": "JobPosting", "title": job["title"], "description": html,
           "identifier": {"@type": "PropertyValue", "name": "JOBFLEX", "value": str(job["id"])},
           "datePosted": job_store.went_live_at(job).isoformat(), "validThrough": job["ends_at"],
           "employmentType": GOOGLE_TYPES.get(job["type"]), "directApply": True,
           "hiringOrganization": {k: x for k, x in {
               "@type": "Organization", "name": job["company"], "logo": job.get("company_logo"),
               "sameAs": job.get("company_website")}.items() if x},
           "jobLocation": address and {"@type": "Place", "address": address}}
    if job["mode"] == "Remote" and len(place) > 1:
        out["jobLocationType"] = "TELECOMMUTE"
        out["applicantLocationRequirements"] = {"@type": "Country", "name": place[-1]}
    if place[-1:] == ["Australia"] and job["salary_min"]:           # the currency of other countries is not stored
        out["baseSalary"] = {"@type": "MonetaryAmount", "currency": "AUD", "value": {
            "@type": "QuantitativeValue", "minValue": job["salary_min"], "maxValue": job["salary_max"], "unitText": "YEAR"}}
    return {k: x for k, x in out.items() if x is not None}


def _missing(what):
    return jsonify({"ok": False, "error": f"{what} not found."}), 404


def _failed(errors, status=422):
    return jsonify({"ok": False, "error": " ".join(errors.values()), "errors": errors}), status


def _body():
    """The JSON object that was sent, after checking the form token."""
    payments.guard_json()
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@bp.after_request
def _private(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------- session --
@bp.get("/session")
def get_session():
    role = "employer" if current_employer() else "seeker" if current_seeker() else None
    return jsonify({"ok": True, "signed_in_as": role, "csrf_token": auth_common.csrf_token()})


@bp.post("/logout")
def logout():
    _body()
    session_end.end()
    return jsonify({"ok": True})


@bp.post("/seeker/register")
def seeker_register():
    body = _body()
    _id, signed_in, errors = seeker_auth.create_account(
        v.clean_text(v.text(body, "full_name"), 80), v.normalise_email(v.text(body, "email")), v.text(body, "password"),
        v.text(body, "password_confirm") if "password_confirm" in body else None)
    if errors:
        return _failed(errors)
    return jsonify({"ok": True, "confirm_email": not signed_in, "csrf_token": auth_common.csrf_token()}), 201


@bp.post("/employer/register")
def employer_register():
    body = _body()
    errors = employer_auth.create_account(v.normalise_email(v.text(body, "email")), v.text(body, "password"),
                                          v.text(body, "password_confirm") if "password_confirm" in body else None)
    return _failed(errors) if errors else (jsonify({"ok": True, "confirm_email": True}), 201)


@bp.post("/<any(seeker,employer):role>/login")
def login(role):
    body = _body()
    module = employer_auth if role == "employer" else seeker_auth
    row, errors = module.sign_in(v.normalise_email(v.text(body, "email")), v.text(body, "password"))
    if not row:
        return _failed(errors, 503 if errors.get("form") == auth_common.UNAVAILABLE else 401 if "form" in errors else 422)
    if two_step.waiting(role):                      # next: POST the code to /api/<role>/login/code
        return jsonify({"ok": False, "two_step": True, "error": "Enter the code from your authenticator app.",
                        "csrf_token": auth_common.csrf_token()}), 401
    return _signed_in(role)


def _signed_in(role):
    return jsonify({"ok": True, "signed_in_as": role, "csrf_token": auth_common.csrf_token()})


@bp.post("/<any(seeker,employer):role>/login/code")
def login_code(role):
    body = _body()
    if not two_step.waiting(role):
        return _failed({"form": "Log in with your password first."}, 401)
    row, error = account.finish_login(role, v.text(body, "code"))
    return _signed_in(role) if row else _failed({"code": error}, 401)


# ---------------------------------------------------------------- jobs --
def search_jobs():
    """One page of the live jobs for the words and filters in the address. When nothing is called q, a typing mistake is
    corrected and "corrected_to" says what was searched for."""
    args = request.args
    search = job_alerts.clean({"keywords": args.get("q", ""), "location": args.get("location", ""), "filters": {
        "types": args.getlist("type"), "modes": args.getlist("mode"), "industries": args.getlist("industry"),
        "experience": args.get("experience", ""), "min_salary": args.get("salary", type=int) or 0}})
    live = data.live_jobs()
    better = job_alerts.corrected(search["keywords"], live)
    if better:
        search["keywords"] = better
    found = job_alerts.ordered([j for j in live if job_alerts.matches(search, j)], search["keywords"], args.get("sort"))
    page, size = paging.number(), paging.PER_PAGE
    return {"ok": True, "total": len(found), "page": page, "per_page": size, "corrected_to": better or None,
            "jobs": [list_view(j) for j in found[(page - 1) * size:page * size]]}


@bp.get("/jobs")
def jobs():
    """Live jobs, exactly as the Discover Jobs page finds them. sort: newest, salary, or empty for the best fit."""
    return jsonify(search_jobs())


@bp.get("/jobs/<int:job_id>")
def job(job_id):
    found = data.get_job(job_id)
    if not found or found["status"] != "Approved":
        return _missing("Job")
    asked = [{"text": q["text"], "kind": q["kind"]} for q in found["questions"]]    # not the answer the employer hopes for
    return jsonify({"ok": True, "job": {**{k: found[k] for k in DETAIL_FIELDS}, "questions": asked,
                                         **{k: found.get(k) or "" for k in ("company_logo", "company_website")},
                                         "about_company": found["about_company"] or found.get("company_about") or ""}})


# ---------------------------------------------------------- job seekers --
def _sections(row):
    values = seeker_portal._profile_values(row, store.get_profile(row["id"]))
    values.update(skills=seeker_portal._items(values["skills"], 30), interests=seeker_portal._items(values["interests"], 15))
    return {key: {k: values[k] for k in names} for key, names in seeker_portal.SECTION_FIELDS.items()}


@bp.get("/seeker/profile")
@seeker_required
def profile():
    row = current_seeker()
    percent = store.profile_completion(row, store.get_profile(row["id"]))[0]
    return jsonify({"ok": True, "email": row["email"], "percent": percent, "profile": _sections(row)})


@bp.get("/seeker/profile/<section>")
@seeker_required
def profile_section(section):
    sections = _sections(current_seeker())
    if section not in sections:
        return _missing("Profile section")
    return jsonify({"ok": True, "section": section, "values": sections[section]})


@bp.post("/seeker/profile/<section>")
@seeker_required
def save_profile_section(section):
    body = _body()
    if section not in seeker_portal.SECTION_FIELDS:
        return _missing("Profile section")
    _values, errors = seeker_portal.save_section(current_seeker(), section, body)
    if errors:
        return _failed(errors)
    return jsonify({"ok": True, "section": section}), 201


def _resume(seeker_id):
    row = store.get_resume(seeker_id)
    if not row:
        return None
    profile = store.get_profile(seeker_id)
    fit = role_skills.for_profile(seeker_portal.target_role(profile, row), profile)
    return {**{k: row[k] for k in ("template", "summary", "updated_at")}, "target_role": fit["role"],
            "content": resume_builder.clean(row.get("content") or ""),
            "role_skills_found": fit["have"], "role_skills_missing": fit["missing"]}


@bp.get("/seeker/resume")
@seeker_required
def resume():
    return jsonify({"ok": True, "resume": _resume(current_seeker()["id"])})


@bp.post("/seeker/resume")
@seeker_required
def save_resume():
    seeker_id = current_seeker()["id"]
    seeker_portal.save_resume(seeker_id, _body())
    return jsonify({"ok": True, "resume": _resume(seeker_id)}), 201


@bp.get("/seeker/applications")
@seeker_required
def applications():
    every = seeker_portal._applications_view(current_seeker()["id"])
    rows, page, pages = paging.page_of(every)
    return jsonify({"ok": True, "total": len(every), "page": page, "pages": pages, "applications": [
        {"id": a["id"], "status": a["status"], "applied_at": a["applied_at"], "job": list_view(a["job"])} for a in rows]})


@bp.get("/seeker/saved")
@seeker_required
def saved():
    found = (data.get_job(i) for i in store.saved_job_ids(current_seeker()["id"]))
    return jsonify({"ok": True, "jobs": [list_view(j) for j in found if j]})


@bp.get("/seeker/searches")
@seeker_required
def searches():
    return jsonify({"ok": True, "searches": [
        {k: s[k] for k in ("id", "name", "details", "url", "frequency")}
        for s in job_alerts.for_seeker(current_seeker()["id"])]})


# ------------------------------------------------------------ employers --
@bp.get("/employer/company")
@employer_required
def company():
    hidden = ("id", "employer_id", "initials", "color", "logo_path")
    return jsonify({"ok": True, "email": current_login()["email"],
                    "company": {k: x for k, x in current_company().items() if k not in hidden}})


@bp.get("/employer/jobs")
@employer_required
def employer_jobs():
    return jsonify({"ok": True, "jobs": [
        {**list_view(j), "status": j["status"], "views": j["views"], "applications": j["applications_count"]}
        for j in job_store.jobs_for_employer(current_employer())]})


@bp.get("/employer/cart")
@employer_required
def cart():
    jobs = job_store.unpaid(current_employer())
    return jsonify({"ok": True, "jobs": [list_view(j) for j in jobs], "unit_price": payments.job_price(),
                    "total": float(payments.bulk_total(len(jobs))), "currency": data.JOB_POST_CURRENCY})


@bp.get("/employer/jobs/<int:job_id>")
@employer_required
def employer_job(job_id):
    found = data.get_job(job_id)
    if not found or not job_store._owns(current_employer(), found):
        return _missing("Job")
    return jsonify({"ok": True, "status": found["status"], "job": job_store.form_values(found)})


@bp.get("/employer/applicants")
@employer_required
def applicants():
    """The newest applicants first, one page at a time."""
    found, page, size = job_store.candidates_for_employer(current_employer()), paging.number(), paging.PER_PAGE
    return jsonify({"ok": True, "total": len(found), "page": page, "per_page": size,
                    "pages": max(1, -(-len(found) // size)), "applicants": found[(page - 1) * size:page * size]})


# ------------------------------------------------------------- messages --
def _conversation(role, application_id):
    me = current_employer() if role == "employer" else current_seeker()
    return me, inbox._conversation(role, me, application_id)


def _file(role, m):
    return {"name": m.get("file_name") or "File", "size": m.get("file_size") or 0,
            "url": f"/{role}/messages/{m['application_id']}/file/{m['id']}"} if m.get("file_path") else None


def _thread(role, application_id, after=0, me=None):
    """after: only the messages after this id (the open page asks for new ones); that also marks them as read."""
    found = inbox.read_thread(role, me, application_id) if me else inbox._or_nothing(lambda: inbox._messages([application_id]), [])
    return {"ok": True, "limit": inbox.MESSAGE_LIMIT, "left": inbox.messages_left(role, found),
            "blocked": bool(inbox.blocked_by(application_id)),
            "messages": [{**{k: m[k] for k in ("id", "sender", "body", "created_at")}, "file": _file(role, m)}
                         for m in found if m["id"] > after]}


def _read_messages(role, application_id):
    me, found = _conversation(role, application_id)
    if not found:
        return _missing("Application")
    after = request.args.get("after", type=int)
    return jsonify(_thread(role, application_id) if after is None else _thread(role, application_id, after, me))


@bp.get("/unread")
def unread():
    """The numbers of the bell and the messages, for the top bar of an open page."""
    role, me = ("employer", current_employer()) if current_employer() else ("seeker", current_seeker())
    if not me:
        return jsonify({"ok": False, "error": "Please log in."}), 401
    return jsonify({"ok": True, **inbox.unread_counts(role, me["id"])})


def _send_message(role, application_id):
    body = _body()
    me, found = _conversation(role, application_id)
    if not found:
        return _missing("Application")
    status, error = inbox.send_message(role, me, *found, inbox.clean_body(body.get("body")))
    if error:
        return jsonify({"ok": False, "error": error}), status
    return jsonify(_thread(role, application_id)), 201


@bp.get("/seeker/messages/<int:application_id>")
@seeker_required
def seeker_messages(application_id):
    return _read_messages("seeker", application_id)


@bp.post("/seeker/messages/<int:application_id>")
@seeker_required
def seeker_send(application_id):
    return _send_message("seeker", application_id)


@bp.get("/employer/messages/<int:application_id>")
@employer_required
def employer_messages(application_id):
    return _read_messages("employer", application_id)


@bp.post("/employer/messages/<int:application_id>")
@employer_required
def employer_send(application_id):
    return _send_message("employer", application_id)
