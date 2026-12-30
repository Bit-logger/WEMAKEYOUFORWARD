"""
Job-seeker portal: dashboard data, My Profile, My Applications, Resume Builder,
Job Matches, and the JSON APIs behind Save / Apply.
"""
import calendar
import re
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for

import cv_files
import data
import groq_service
import paging
import resume_builder
import role_skills
import inbox
import job_store
import matching
import questions
import security
import seeker_store as store
import validators as v
from seeker_auth import bp, current_seeker, seeker_required

api_bp = Blueprint("seeker_api", __name__)

WORK_RIGHTS = ["Citizen", "Permanent resident", "Work visa (full work rights)",
               "Work visa (limited work rights)", "Student visa", "Other"]
SECTION_KEYS = [s["key"] for s in store.PROFILE_SECTIONS]
SECTION_FIELDS = {
    "basic": ("full_name", "headline", "phone", "location"),
    "education": ("education",),
    "skills": ("skills", "interests"),
    "experience": ("experience", "no_experience"),
    "additional": ("pref_job_type", "pref_work_mode", "pref_location", "work_rights", "linkedin", "portfolio",
                   "visible_to_employers"),
}
MAX_EDU, MAX_EXP = 5, 5


# --------------------------------------------------------------- shared --
def _live_jobs():
    return data.live_jobs()


def portal_context():
    """Everything the dashboard and sibling pages need about the signed-in seeker."""
    row = current_seeker()
    profile = store.get_profile(row["id"])
    resume = store.get_resume(row["id"])
    percent, sections = store.profile_completion(row, profile)
    applied = store.applied_job_ids(row["id"])
    return {
        "row": row, "profile": profile, "resume": resume,
        "percent": percent, "sections": sections,
        "resume_status": store.resume_status(row, profile, resume),
        "matches": matching.rank_jobs(data.all_jobs(), profile, resume, applied),
    }


def _progress_months(apps, today=None, months=3):
    """Real monthly figures for the progress chart: jobs applied for in each month, and how many reached interview."""
    today = today or date.today()
    index = today.year * 12 + today.month - 1
    out = []
    for i in range(index - months + 1, index + 1):
        year, month = divmod(i, 12)
        rows = [a for a in apps if str(a.get("applied_at") or "").startswith(f"{year:04d}-{month + 1:02d}")]
        out.append({"label": calendar.month_abbr[month + 1], "applied": len(rows),
                    "interviews": sum(1 for a in rows if a["status"] in ("Interview", "Offer", "Hired"))})
    top = max((m["applied"] for m in out), default=0) or 1
    for m in out:
        m["applied_pct"] = round(100 * m["applied"] / top)
        m["interview_pct"] = round(100 * m["interviews"] / top)
    return out


def _applications_view(seeker_id):
    out = []
    apps = store.get_applications(seeker_id)
    for a in apps:
        job = data.get_job(a["job_id"])
        if job:
            out.append({**a, "job": job, "applied_label": store.format_date(a.get("applied_at"))})
    return out


def upcoming_interviews(apps):
    """Interviews that are still ahead, soonest first. Those without a time yet come last."""
    now = datetime.now(timezone.utc).isoformat()
    ahead = [a for a in apps if a["status"] == "Interview" and (a.get("interview_at") or "9999") >= now]
    return sorted(ahead, key=lambda a: a.get("interview_at") or "9999")


def _csv_list(raw, max_items, max_len=40):
    seen, items = set(), []
    for part in (raw or "").replace("\n", ",").split(","):
        item = v.clean_text(part, max_len)
        if item and item.lower() not in seen:
            seen.add(item.lower())
            items.append(item)
    return items[:max_items]


def _pad(rows, minimum, maximum, blank):
    rows = list(rows)[:maximum]
    target = min(maximum, max(minimum, len(rows) + 1))
    return rows + [dict(blank) for _ in range(target - len(rows))]


def _link(value):
    """People type linkedin.com/in/me: add the https:// for them."""
    value = _t(value, 200)
    return f"https://{value}"[:200] if value and re.match(r"[\w-]+(\.[\w-]+)+(/|$)", value) else value


def _years(row):
    """(start year, end year) of a job when both were typed with a year."""
    found = [re.findall(r"\b(?:19|20)\d\d\b", row[key]) for key in ("start", "end")]
    return (int(found[0][0]), int(found[1][-1])) if all(found) else (0, 0)


def _valid_url(value):
    if not value:
        return True
    u = urlparse(value)
    return u.scheme in ("http", "https") and bool(u.netloc) and len(value) <= 200


# --------------------------------------------------------- My Profile --
EDU_BLANK = {"qualification": "", "institution": "", "year": ""}
EXP_BLANK = {"title": "", "company": "", "start": "", "end": "", "description": ""}


def _profile_values(row, profile):
    return {
        "full_name": row["full_name"], "headline": profile["headline"], "phone": profile["phone"],
        "location": profile["location"],
        "education": profile["education"], "experience": profile["experience"],
        "no_experience": profile["no_experience"],
        "skills": ", ".join(profile["skills"]), "interests": ", ".join(profile["interests"]),
        "pref_job_type": profile["pref_job_type"], "pref_work_mode": profile["pref_work_mode"],
        "pref_location": profile["pref_location"], "work_rights": "Citizen" if profile["work_rights"] == "Australian citizen" else profile["work_rights"],
        "linkedin": profile["linkedin"], "portfolio": profile["portfolio"],
        "visible_to_employers": profile["visible_to_employers"],
    }


def _render_profile(values=None, errors=None, open_section=None):
    ctx = portal_context()
    vals = values or _profile_values(ctx["row"], ctx["profile"])
    missing = [s for s in ctx["sections"] if not s["done"]]
    if open_section is None and request.args.get("edit") in SECTION_KEYS:
        open_section = request.args["edit"]
    if open_section is None and missing:
        open_section = missing[0]["key"]
    return render_template(
        "seeker/profile.html", **ctx, values=vals, errors=errors or {}, open_section=open_section,
        edu_rows=_pad(vals["education"], 2, MAX_EDU, EDU_BLANK),
        exp_rows=_pad(vals["experience"], 2, MAX_EXP, EXP_BLANK),
        job_types=data.JOB_TYPES, work_modes=data.WORK_MODES, locations=data.LOCATIONS,
        work_rights_options=WORK_RIGHTS)


@bp.get("/profile")
@seeker_required
def profile():
    return _render_profile()


def _t(value, limit):
    """Clean text from a form or from JSON (where a value can be anything)."""
    return v.clean_text(str(value) if isinstance(value, (str, int, float)) else "", limit)


def _items(value, count):
    return _csv_list(",".join(_t(x, 40) for x in value) if isinstance(value, list) else _t(value, 2000), count)


def _rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def form_payload(section, form):
    """The fields of a profile form in the shape the API uses."""
    if section == "education":
        return {"education": [{"qualification": q, "institution": i, "year": y} for q, i, y in zip(
            form.getlist("edu_qualification"), form.getlist("edu_institution"), form.getlist("edu_year"))]}
    if section == "experience":
        return {"no_experience": form.get("no_experience") == "1", "experience": [
            {"title": t, "company": c, "start": s, "end": e, "description": d} for t, c, s, e, d in zip(
                form.getlist("exp_title"), form.getlist("exp_company"), form.getlist("exp_start"),
                form.getlist("exp_end"), form.getlist("exp_description"))]}
    out = form.to_dict()
    if section == "additional":
        out["visible_to_employers"] = form.get("visible_to_employers") == "on"
    return out


def save_section(row, section, f):
    """Check and save one profile section. Returns (values to show again, errors by field)."""
    values = _profile_values(row, store.get_profile(row["id"]))
    errors, fields = {}, {}

    if section == "basic":
        values.update(full_name=_t(f.get("full_name"), 80), headline=_t(f.get("headline"), 80),
                      phone=_t(f.get("phone"), 20), location=_t(f.get("location"), 160))
        if len(values["full_name"]) < 2:
            errors["full_name"] = "Enter your full name."
        if not values["headline"]:
            errors["headline"] = "Add a headline, like “Software Developer”."
        digits = v.digits_only(values["phone"])
        if not 8 <= len(digits) <= 15:
            errors["phone"] = "Enter a valid phone number."
        if not values["location"]:
            errors["location"] = "Tell us where you're based."
        fields = {k: values[k] for k in ("headline", "phone", "location")}

    elif section == "education":
        rows = [{"qualification": _t(r.get("qualification"), 100), "institution": _t(r.get("institution"), 100),
                 "year": _t(r.get("year"), 4)} for r in _rows(f.get("education"))]
        rows = [r for r in rows if any(r.values())][:MAX_EDU]
        values["education"] = rows
        for r in rows:
            if not r["qualification"] or not r["institution"]:
                errors["education"] = "Each entry needs a qualification and an institution."
            elif r["year"] and not (r["year"].isdecimal() and 1950 <= int(r["year"]) <= date.today().year + 6):
                errors["education"] = f"Enter a year between 1950 and {date.today().year + 6}, like 2024."
        fields = {"education": rows}

    elif section == "skills":
        skills, interests = _items(f.get("skills"), 30), _items(f.get("interests"), 15)
        values.update(skills=", ".join(skills), interests=", ".join(interests))
        if len(skills) < 3:
            errors["skills"] = "Add at least 3 skills, separated by commas."
        fields = {"skills": skills, "interests": interests}

    elif section == "experience":
        rows = [{"title": _t(r.get("title"), 100), "company": _t(r.get("company"), 100), "start": _t(r.get("start"), 20),
                 "end": _t(r.get("end"), 20), "description": str(r.get("description") or "").strip()[:500]}
                for r in _rows(f.get("experience"))]
        rows = [r for r in rows if any(r.values())][:MAX_EXP]
        no_exp = f.get("no_experience") is True
        values.update(experience=rows, no_experience=no_exp)
        if any(not r["title"] or not r["company"] for r in rows):
            errors["experience"] = "Each role needs a job title and a company."
        elif any(end < start for start, end in map(_years, rows)):
            errors["experience"] = "A role can't end before it starts. Check the start and end dates."
        elif not rows and not no_exp:
            errors["experience"] = "Add a role, or tick “I don't have work experience yet”."
        fields = {"experience": rows, "no_experience": no_exp and not rows}

    elif section == "additional":
        jt, wm, wr = f.get("pref_job_type"), f.get("pref_work_mode"), f.get("work_rights")
        visible = f.get("visible_to_employers")
        values.update(pref_job_type=jt if jt in data.JOB_TYPES else "",
                      pref_work_mode=wm if wm in data.WORK_MODES else "",
                      pref_location=_t(f.get("pref_location"), 160),
                      work_rights=wr if wr in WORK_RIGHTS else "",
                      linkedin=_link(f.get("linkedin")), portfolio=_link(f.get("portfolio")),
                      visible_to_employers=visible if isinstance(visible, bool) else values["visible_to_employers"])
        if not values["work_rights"]:
            errors["additional"] = "Choose your work rights."
        elif not (values["pref_job_type"] or values["pref_work_mode"] or values["pref_location"]):
            errors["additional"] = "Add at least one job preference so we can match you better."
        for key in ("linkedin", "portfolio"):
            if not _valid_url(values[key]):
                errors["additional"] = "Enter a full link, like https://linkedin.com/in/your-name."
        fields = {k: values[k] for k in ("pref_job_type", "pref_work_mode", "pref_location", "work_rights",
                                         "linkedin", "portfolio", "visible_to_employers")}

    if not errors:
        if section == "basic":
            store.update_seeker(row["id"], full_name=values["full_name"])
        store.save_profile_fields(row["id"], **fields)
    return values, errors


@bp.post("/profile/<section>")
@seeker_required
def profile_save(section):
    """The page itself saves through /api/seeker/profile/<section>; this works without JavaScript."""
    if section not in SECTION_KEYS:
        return render_template("404.html"), 404
    values, errors = save_section(current_seeker(), section, form_payload(section, request.form))
    if errors:
        return _render_profile(values=values, errors=errors, open_section=section), 422
    flash(f"{next(s['label'] for s in store.PROFILE_SECTIONS if s['key'] == section)} saved.", "success")
    return redirect(url_for("seeker.profile"))


# ---------------------------------------------------- My Applications --
@bp.get("/applications")
@seeker_required
def applications():
    row = current_seeker()
    apps = _applications_view(row["id"])
    counts = {s: sum(1 for a in apps if a["status"] == s) for s in store.APPLICATION_STATUSES}
    active = request.args.get("status") if request.args.get("status") in store.APPLICATION_STATUSES else None
    query, one = v.clean_text(request.args.get("q"), 100), request.args.get("application")       # one: from a notification
    shown = [a for a in apps if (not active or a["status"] == active)
             and query.lower() in " ".join((a["job"]["company"], a["job"]["title"], a["job"]["location"], a["status"],
                                        "not selected" if a["status"] == "Rejected" else "")).lower()]
    shown, page, pages = paging.page_of(shown, (lambda a: str(a["id"]) == one) if one else None)
    return render_template("seeker/applications.html", apps=shown, total=len(apps), counts=counts, page=page, pages=pages,
                           query=query, keep={k: x for k, x in (("status", active), ("q", query)) if x}, active=active,
                           statuses=store.APPLICATION_STATUSES, progress_months=_progress_months(apps),
                           upcoming=upcoming_interviews(apps))


# ------------------------------------------------------ Resume Builder --
def _saved_cv(seeker_id):
    try:
        cv = cv_files.get(seeker_id)
    except cv_files.CVUnavailable:
        return None
    return cv and {"file_name": cv["file_name"], "uploaded_label": store.format_date(cv["uploaded_at"])}


def save_resume(seeker_id, f):
    template = f.get("template")
    if template not in [t["id"] for t in store.RESUME_TEMPLATES]:
        template = "modern"
    content = None                      # not sent: keep the saved one; "" goes back to the resume from the profile
    if isinstance(f.get("content"), (str, dict)):
        content = resume_builder.clean(f["content"]) or ""
    summary = content["summary"] if content else _t(f.get("summary"), 600)
    return store.save_resume(seeker_id, template, summary, _t(f.get("target_role"), 120) if "target_role" in f else None,
                             content)


def target_role(profile, saved):
    """The role the resume is written for: the saved one, else the headline of the profile."""
    return (saved or {}).get("target_role") or profile.get("headline") or ""


@bp.route("/resume", methods=["GET", "POST"])
@seeker_required
def resume():
    row = current_seeker()
    profile = store.get_profile(row["id"])
    existing = store.get_resume(row["id"])
    if request.method == "POST":
        if not save_resume(row["id"], request.form):
            flash("Your changes to the resume could not be saved. Please download it, and try again later.", "error")
            return redirect(url_for("seeker.resume"))
        saved = store.get_resume(row["id"])
        status = store.resume_status(row, profile, saved)
        flash("Resume saved. It's now used for job matching." if status == "Completed"
              else "Resume saved. Complete the checklist to finish it.", "success")
        return redirect(url_for("seeker.resume"))
    current = existing or {"template": "modern", "summary": "", "updated_at": ""}
    role = target_role(profile, existing)
    own = resume_builder.clean((existing or {}).get("content") or "")
    from_profile = resume_builder.from_profile(row, profile, existing, role)
    return render_template(
        "seeker/resume.html", fit=role_skills.for_profile(role, profile), resume=existing, current=current,
        shown=own or from_profile, from_profile=from_profile, edited=bool(own), has_facts=bool(resume_builder.facts(profile)),
        cv=_saved_cv(row["id"]),
        templates=store.RESUME_TEMPLATES, status=store.resume_status(row, profile, existing),
        requirements=store.resume_requirements(row, profile, existing),
        updated_label=store.format_date(existing["updated_at"]) if existing else "")


# --------------------------------------------------------- Job matches --
@bp.get("/matches")
@seeker_required
def matches():
    context = portal_context()
    context["matches"], page, pages = paging.page_of(context["matches"])
    return render_template("seeker/matches.html", **context, page=page, pages=pages)


# --------------------------------------------------------- Saved Roles --
@bp.get("/saved")
@seeker_required
def saved():
    row = current_seeker()
    saved_ids = store.saved_job_ids(row["id"])
    saved_jobs = [j for j in (data.get_job(jid) for jid in saved_ids) if j]
    saved_jobs, page, pages = paging.page_of(saved_jobs)
    ctx = portal_context()
    return render_template("seeker/saved.html", **ctx, saved_jobs=saved_jobs, page=page, pages=pages,
                           applied_ids=store.applied_job_ids(row["id"]), salary_label=data.salary_label)


# --------------------------------------------------- Interview Practice --
@bp.get("/interview-practice")
@bp.get("/interview")
@seeker_required
def interview_practice():
    ctx = portal_context()
    return render_template("seeker/interview_practice.html", **ctx, plan=store.get_interview_plan(ctx["row"]["id"]))


# ------------------------------------------------------------ JSON APIs --
AI_LIMIT = "You're using the AI tools very quickly. Please wait a minute and try again."


def _too_many_ai_calls():
    """Every AI answer costs money, so one person can ask for ten a minute."""
    return security.too_often(("ai", current_seeker()["id"]), 10)


def _resume_input():
    """(form, text of the uploaded file and of the box). Raises cv_files.CVError when the file cannot be used."""
    form = request.get_json(silent=True) or request.form
    typed, extracted = v.text(form, "resume_text").strip(), ""
    file = request.files.get("resume_file")
    if file and file.filename:
        try:
            _kind, extracted = cv_files.extract_text(file.stream.read(cv_files.MAX_BYTES + 1), file.filename)
        except cv_files.CVUnreadable:
            if not typed:                       # otherwise carry on with the typed text
                raise
        if not extracted and not typed:
            raise cv_files.CVError("No text was found in this file (scanned image?). Paste the text of your resume instead.")
    return form, "\n\n".join(x for x in (typed, extracted) if x)


@api_bp.post("/api/seeker/resume/analyze")
@seeker_required
def api_resume_analyze():
    """Written advice for an existing resume."""
    try:
        form, text = _resume_input()
    except cv_files.CVError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    if not text:
        return jsonify({"ok": False, "error": "Upload a resume or paste its text first."}), 400
    if _too_many_ai_calls():
        return jsonify({"ok": False, "error": AI_LIMIT}), 429
    role = (v.text(form, "target_role").strip() or store.get_profile(current_seeker()["id"]).get("headline") or "")[:120]
    return jsonify({"ok": True, "report": groq_service.review_resume(text, role, *role_skills.compare(role, text))})


@api_bp.post("/api/seeker/resume/generate")
@seeker_required
def api_resume_generate():
    """The AI writes a complete resume from the person's notes, their old resume and their profile. It is not saved here:
    the person reads it first."""
    try:
        form, text = _resume_input()
    except cv_files.CVError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    row = current_seeker()
    profile = store.get_profile(row["id"])
    if form.get("use_profile") in (True, "1"):
        text = "\n\n".join(x for x in (text, resume_builder.facts(profile)) if x)
    if len(text) < 30:
        return jsonify({"ok": False, "error": "Tell us a little about your work first: your jobs, what you did, your education "
                                              "and your skills."}), 400
    if _too_many_ai_calls():
        return jsonify({"ok": False, "error": AI_LIMIT}), 429
    role = (v.text(form, "target_role").strip() or profile.get("headline") or "")[:120]
    try:
        resume, questions = groq_service.write_resume(text, role, v.text(form, "job_ad").strip())
    except groq_service.AIUnavailable as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    check = resume_builder.to_check(resume, f"{text}\n{role}")
    own = resume_builder.from_profile(row, profile, None, role)
    resume.update(name=own["name"], contact=own["contact"])
    return jsonify({"ok": True, "resume": resume, "check": check, "questions": questions})


@api_bp.post("/api/seeker/resume/word")
@seeker_required
def api_resume_word():
    """The resume on the page as a Word file."""
    body = request.get_json(silent=True) or {}
    resume = resume_builder.clean(body.get("resume"))
    if not resume:
        return jsonify({"ok": False, "error": "Your resume is empty."}), 400
    return Response(resume_builder.word(resume, v.text(body, "template")), mimetype=cv_files.MIME["docx"],
                    headers={"Content-Disposition": 'attachment; filename="Resume.docx"', "Cache-Control": "no-store"})


# ------------------------------------------------------------- CV file --
@api_bp.post("/api/seeker/cv")
@seeker_required
def api_cv_upload():
    """Keep a copy of the seeker's CV. Employers see it only for jobs this seeker applied to."""
    file = request.files.get("cv_file")
    if not file or not file.filename:
        return jsonify({"ok": False, "error": "Choose a file first."}), 400
    try:
        cv = cv_files.save(current_seeker()["id"], file.filename, file.stream.read(cv_files.MAX_BYTES + 1))
    except cv_files.CVUnavailable as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    except cv_files.CVError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True, "file_name": cv["file_name"]})


@api_bp.post("/api/seeker/cv/delete")
@seeker_required
def api_cv_delete():
    try:
        cv_files.delete(current_seeker()["id"])
    except cv_files.CVUnavailable as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    return jsonify({"ok": True})


@bp.get("/cv")
@seeker_required
def cv_download():
    try:
        target = cv_files.link(current_seeker()["id"])
    except cv_files.CVUnavailable as exc:
        flash(str(exc), "error")
        return redirect(url_for("seeker.resume"))
    if not target:
        return render_template("404.html"), 404
    return redirect(target)


@api_bp.post("/api/seeker/resume/apply-to-profile")
@seeker_required
def api_resume_apply_to_profile():
    """Save the summary and add newly listed skills. Nothing the seeker already has is removed."""
    data_payload = request.get_json(silent=True) or {}
    summary = v.clean_text(data_payload.get("summary"), 600)
    skills = data_payload.get("skills")
    row = current_seeker()
    if summary:
        current = store.get_resume(row["id"]) or {}
        store.save_resume(row["id"], current.get("template") or "modern", summary)
    have = store.get_profile(row["id"])["skills"]
    if isinstance(skills, list) and skills:
        have = _csv_list(",".join([*have, *(str(s) for s in skills)]), 30)
        store.save_profile_fields(row["id"], skills=have)
    return jsonify({"ok": True, "skills": have})


@api_bp.post("/api/seeker/interview/generate")
@seeker_required
def api_interview_generate():
    data_payload = request.get_json(silent=True) or request.form
    job_role = v.text(data_payload, "job_role").strip()
    job_description = v.text(data_payload, "job_description").strip()
    company_requirements = v.text(data_payload, "company_requirements").strip()
    try:
        target_days = int(data_payload.get("target_days") or 7)
    except (TypeError, ValueError, OverflowError):
        target_days = 7

    if problem := v.validate_job_role(job_role):
        return jsonify({"ok": False, "error": problem}), 400

    if _too_many_ai_calls():
        return jsonify({"ok": False, "error": AI_LIMIT}), 429
    roadmap = groq_service.generate_interview_roadmap(job_role[:120], job_description, company_requirements, target_days)
    store.save_interview_plan(current_seeker()["id"], roadmap)
    return jsonify({"ok": True, "plan": roadmap})


@api_bp.post("/api/seeker/interview/answer")
@seeker_required
def api_interview_answer():
    """Remember a quiz answer. The topic analysis and the retrained plan are made from these."""
    payload = request.get_json(silent=True) or {}
    plan = store.get_interview_plan(current_seeker()["id"])
    try:
        day = next(d for d in plan["days"] if d["day"] == payload["day"])
        number, chosen = int(payload["question"]), int(payload["choice"])
        quiz = day["diagnostic_quiz"][number]
        if number < 0 or not 0 <= chosen < len(quiz["options"]):
            raise IndexError
    except (StopIteration, KeyError, TypeError, ValueError, OverflowError, IndexError):
        return jsonify({"ok": False, "error": "Question not found. Reload the page and try again."}), 404
    day["answers"] = {**(day.get("answers") or {}), str(number): chosen}
    store.save_interview_plan(current_seeker()["id"], plan)
    return jsonify({"ok": True, "correct": chosen == quiz.get("correct_index")})


@api_bp.post("/api/seeker/interview/retrain")
@seeker_required
def api_interview_retrain():
    plan = store.get_interview_plan(current_seeker()["id"])
    if not plan or not groq_service.retrain_plan(plan):
        return jsonify({"ok": False, "error": "There are no wrong answers to practise yet. Answer some quiz questions "
                                              "first."}), 400
    store.save_interview_plan(current_seeker()["id"], plan)
    return jsonify({"ok": True, "plan": plan})


@api_bp.post("/api/seeker/interview/ask")
@seeker_required
def api_interview_ask():
    data_payload = request.get_json(silent=True) or {}
    topic = v.text(data_payload, "topic").strip()
    question = v.text(data_payload, "question").strip()

    if not question:
        return jsonify({"ok": False, "error": "Question is required."}), 400

    if _too_many_ai_calls():
        return jsonify({"ok": False, "error": AI_LIMIT}), 429
    try:
        return jsonify({"ok": True, "answer": groq_service.ask_interview_ai(topic, question)})
    except groq_service.AIUnavailable as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503


@api_bp.post("/api/jobs/<int:job_id>/save")
@seeker_required
def api_toggle_save(job_id):
    if not data.get_job(job_id):
        return jsonify({"ok": False, "error": "Job not found."}), 404
    row = current_seeker()
    saved = store.toggle_saved(row["id"], job_id)
    return jsonify({"ok": True, "saved": saved, "saved_count": len(store.saved_job_ids(row["id"]))})


@api_bp.post("/api/jobs/<int:job_id>/apply")
@seeker_required
def api_apply(job_id):
    job = data.get_job(job_id)
    if not job or job["status"] != "Approved":
        return jsonify({"ok": False, "error": "This job is no longer open."}), 404
    row = current_seeker()
    form = request.get_json(silent=True) or {}
    note = v.text(form, "cover_note").strip()[:1000]
    answers = []
    if job.get("questions") and job_id not in store.applied_job_ids(row["id"]):
        if "answers" not in form:                       # one-click apply from a list: the questions are on the job page
            return jsonify({"ok": False, "error": "This employer asks a few questions.",
                            "next": url_for("job_details", job_id=job_id, apply=1)})
        try:
            answers = questions.answered(job["questions"], form["answers"])
        except questions.QuestionError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
    # The application row in Supabase is what the employer sees on their Applicants board.
    created = store.add_application(row["id"], job_id, note, answers)
    if created:
        inbox.new_application(job)
    return jsonify({"ok": True, "already_applied": not created}), 201 if created else 200


@api_bp.post("/api/seeker/applications/<int:application_id>/remove")
@seeker_required
def api_application_remove(application_id):
    row = current_seeker()
    app_row = store.get_application(row["id"], application_id)
    if not app_row:
        return jsonify({"ok": False, "error": "Application not found."}), 404
    if app_row.get("stage") == "Rejected":      # otherwise applying again would hide the decision from the employer
        return jsonify({"ok": False, "error": "The employer has already decided on this application, so it can't be "
                                              "withdrawn any more."}), 409
    if not store.remove_application(row["id"], application_id):
        return jsonify({"ok": False, "error": "Application not found."}), 404
    job = data.get_job(app_row["job_id"])
    if job and app_row["status"] not in job_store.ANSWERED:
        inbox.application_withdrawn(job)
    return jsonify({"ok": True})


REPORT_REASONS = ["It looks like a scam", "The details are wrong or misleading", "It is discriminatory or offensive",
                  "It asks for money or bank details", "Something else"]


@api_bp.post("/api/jobs/<int:job_id>/report")
@seeker_required
def api_report_job(job_id):
    job, payload = data.get_job(job_id), request.get_json(silent=True) or {}
    if not job or job["status"] != "Approved":
        return jsonify({"ok": False, "error": "Job not found."}), 404
    if payload.get("reason") not in REPORT_REASONS:
        return jsonify({"ok": False, "error": "Choose a reason."}), 400
    details = v.clean_text(payload.get("details"), 500)
    new = job_store.add_report(job, current_seeker()["id"], payload["reason"] + (f": {details}" if details else ""))
    return jsonify({"ok": True, "message": "Thank you. Our team will look at this job." if new
                    else "You have already reported this job."}), 201 if new else 200
