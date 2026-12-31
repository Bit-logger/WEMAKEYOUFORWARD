"""Admin pages and APIs: payments, plans, jobs, applications, prices, website texts, company reviews and services.

Pages live under the secret admin address. APIs live under /api/admin/ and are protected in app.guard_admin_area():
signed-in admin, CSRF token, the permission in API_RULES and - where the second value is True - a fresh passkey check.
Every call is written to the audit log by app.audit_admin_api(); _note() adds ids and settings, never personal data.
"""
import logging
from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

import admin_auth as aa
import admin_auto as auto
import admin_desk as desk
import admin_insights as insights
import admin_people as people
import admin_records as rec
import au_time
import auth_common
import data
import inbox
import job_store
import launch_check
import payments
import price_plans
import questions
import reviews
import security
import services
import settings_store
import site_content
import validators as v
from db import schema_missing

log = logging.getLogger(__name__)

RUN_SQL = "The database update is missing. Run the newest files of the supabase folder in Supabase first (migration_008 to 010)."

# endpoint -> (permission, fresh passkey check needed)
API_RULES = {
    "adminmanage.api_automation": ("settings.manage", True),
    "adminmanage.api_jobs_bulk": ("jobs.moderate", False),
    "adminmanage.api_search": ("users.manage", False),
    "adminmanage.api_export": ("dashboard.view", True),         # and the permission of the list, see people.FILES
    "adminmanage.api_refund_decline": ("payments.view", True),
    "adminmanage.api_job_create": ("jobs.edit", False),
    "adminmanage.api_job_update": ("jobs.edit", False),
    "adminmanage.api_application_create": ("applications.manage", False),
    "adminmanage.api_application_stage": ("applications.manage", False),
    "adminmanage.api_price_create": ("prices.manage", True),
    "adminmanage.api_price_update": ("prices.manage", True),
    "adminmanage.api_price_active": ("prices.manage", True),
    "adminmanage.api_price_delete": ("prices.manage", True),
    "adminmanage.api_content_save": ("content.manage", True),
    "adminmanage.api_content_reset": ("content.manage", True),
    "adminmanage.api_review_status": ("reviews.manage", False),
    "adminmanage.api_review_reply": ("reviews.manage", False),
    "adminmanage.api_review_delete": ("reviews.manage", True),
    "adminmanage.api_test_email": ("services.manage", False),
    "adminmanage.api_service_create": ("services.manage", True),
    "adminmanage.api_service_update": ("services.manage", True),
    "adminmanage.api_service_delete": ("services.manage", True),
}


def _note(**details):
    g.audit_extra = details


def _page_number():
    return max(1, min(request.args.get("page", 1, type=int) or 1, 100_000))


def create_blueprint(admin_path):
    bp = Blueprint("adminmanage", __name__)
    base = f"/{admin_path}"

    def page(rule, perm, **options):
        """A signed-in admin page: login first, then the permission; a database problem is said, not hidden."""
        def deco(fn):
            @bp.route(base + rule, **options)
            @wraps(fn)
            def wrapper(*args, **kw):
                admin = aa.current_admin()
                if not admin:
                    return redirect(url_for("adminauth.login"))
                g.admin_ctx = {"me": aa.public_admin(admin), "can": lambda p: aa.has_permission(p, admin), "admin_base": base}
                if perm and not aa.has_permission(perm, admin):
                    aa.audit("permission-denied", status="denied", permission=perm, endpoint=request.endpoint)
                    return _message("No access", "You do not have permission to open this page.", 403)
                try:
                    return fn(*args, **kw)
                except HTTPException:
                    raise
                except Exception as exc:
                    log.exception("Admin page %s failed", request.endpoint)
                    return _message("Not available", RUN_SQL if schema_missing(exc) else
                                    "The database did not answer. Try again in a minute.", 503)
            return wrapper
        return deco

    def show(template, **values):
        return render_template(f"admin_manage/{template}.html", **g.admin_ctx, **values)

    def _message(title, message, status):
        return render_template("admin_auth/message.html", title=title, message=message, **g.admin_ctx), status

    def api(rule):
        """A changing admin API. The access checks already ran in app.guard_admin_area()."""
        def deco(fn):
            @bp.post("/api/admin" + rule)
            @wraps(fn)
            def wrapper(*args, **kw):
                aa.require_admin()
                form = request.get_json(silent=True)
                try:
                    out = fn(form if isinstance(form, dict) else {}, *args, **kw)
                except (rec.FormError, price_plans.PriceError, site_content.ContentError,
                        services.ServiceError) as exc:
                    return jsonify({"ok": False, "error": str(exc), "field": exc.field}), 400
                except HTTPException:
                    raise
                except Exception as exc:
                    log.exception("Admin action %s failed", request.endpoint)
                    return jsonify({"ok": False, "error": RUN_SQL if schema_missing(exc) else
                                    "Not saved: the database did not answer. Try again in a minute."}), 503
                if out is None or out is False:
                    return jsonify({"ok": False, "error": "This entry no longer exists. Reload the page."}), 404
                return jsonify({"ok": True, **out})
            return wrapper
        return deco

    # ------------------------------------------------------------- pages --
    @page("/waiting.json", None)
    def waiting_counts():
        """The numbers in the side menu. The pages ask for them after they are shown, so no page waits for them."""
        return jsonify(desk.badges(g.admin_ctx["can"]))

    @page("/check-jobs", "jobs.moderate")
    def check_jobs():
        found = {k: desk.queue(k) for k in desk.QUEUES}
        which = request.args.get("show", "")
        if which not in found:
            which = "new" if found["new"] and not found["waiting"] else "waiting"
        everyone = job_store.all_jobs()
        rows = found[which][:rec.PAGE_SIZE]
        why = {} if which == "new" else auto.notes(rows)
        rows = [{**j, "hints": [(True, why[i]) for i in [j["id"]] if i in why] + desk.hints(j, everyone)} for j in rows]
        return show("check_jobs", rows=rows, total=len(found[which]), which=which, queues=desk.QUEUES,
                    counts={k: len(x) for k, x in found.items()}, state=rec.job_state, age=desk.age,
                    since=desk.waiting_since, reasons=desk.REASONS)

    @page("/reports", "jobs.moderate")
    def reports_page():
        which = "resolved" if request.args.get("show") == "resolved" else ""
        return show("reports", rows=desk.reports_page(which), which=which, state=rec.job_state, reasons=desk.REASONS, shown=[])

    def _people(template, listing, search):
        """A list with a search. The search is sent by POST: names and email addresses don't belong in web addresses."""
        query, number = "", _page_number()
        if request.method == "POST":
            if auth_common.csrf_failed():
                flash("Your session expired. Please try again.", "error")
                return redirect(request.path)
            query = v.clean_text(request.form.get("q"), 80)
        rows, total = search(query) if query else listing(number)
        return show(template, rows=rows, total=total, query=query, page=number, pages=1 if query else rec.pages(total))

    @page("/employers", "users.manage", methods=["GET", "POST"])
    def employers_page():
        return _people("employers", people.employers, people.find_employers)

    @page("/employers/<int:employer_id>", "users.manage")
    def employer_page(employer_id):
        found = people.employer(employer_id, payments=g.admin_ctx["can"]("payments.view"))
        return show("employer", e=found, state=rec.job_state, reasons=desk.REASONS) if found else \
            _message("Not found", "This employer account no longer exists.", 404)

    @page("/seekers", "users.manage", methods=["GET", "POST"])
    def seekers_page():
        return _people("seekers", people.seekers, people.find_seekers)

    @page("/seekers/<int:seeker_id>", "users.manage")
    def seeker_page(seeker_id):
        found = people.seeker(seeker_id)
        return show("seeker", s=found) if found else _message("Not found", "This job seeker account no longer exists.", 404)

    @page("/insights", "dashboard.view")
    def insights_page():
        days = insights.period(request.args.get("days", type=int))
        return show("insights", m=insights.market(days), days=days, periods=insights.PERIODS, quiet_days=insights.QUIET_DAYS)

    @page("/deletions", "audit.view")
    def deletions_page():
        return show("deletions", deletions=job_store.deletions(200))

    @page("/settings", "settings.manage")
    def settings_page():
        return show("settings", location_scopes=settings_store.SCOPES, location_scope=settings_store.location_scope())

    @page("/automation", "settings.manage")
    def automation_page():
        return show("automation", a=auto.page(), quiet=auto.QUIET, offline=auto.OFFLINE, max_stops=auto.MAX_STOPS)

    @page("/payments", "payments.view")
    def payments_page():
        which, number = request.args.get("show", ""), _page_number()
        which = which if which in rec.PAYMENT_FILTERS else ""
        result = rec.payments_page(which, number)
        return show("payments", filters=rec.PAYMENT_FILTERS, which=which, page=number, pages=rec.pages(result["total"]),
                    totals=rec.payment_totals(), requests=rec.refund_requests(), webhook_ready=payments.enabled() and bool(payments.webhook_secret()), **result)

    @page("/plans", "payments.view")
    def plans_page():
        which = request.args.get("show", "")
        which = which if which in rec.PLAN_FILTERS else ""
        jobs = rec.job_plans()
        counts = {k: sum(1 for r in jobs if not k or r["state"] == k) for k in rec.PLAN_FILTERS}
        rows, number = [r for r in jobs if not which or r["state"] == which], _page_number()
        return show("plans", filters=rec.PLAN_FILTERS, which=which, counts=counts, page=number, pages=rec.pages(len(rows)),
                    jobs=rows[(number - 1) * rec.PAGE_SIZE:number * rec.PAGE_SIZE])

    @page("/find-seeker", "applications.manage", methods=["POST"])
    def find_seeker():
        """Looks an email address up without putting it in a web address (addresses end up in logs)."""
        target = "adminmanage.applications_page"
        if auth_common.csrf_failed():
            flash("Your session expired. Please try again.", "error")
            return redirect(url_for(target))
        person = rec.find_seeker(request.form.get("email"))
        if not person:
            flash("No job seeker has this email address.", "error")
            return redirect(url_for(target))
        return redirect(url_for(target, seeker=person["id"]))

    @page("/jobs", "jobs.edit")
    def jobs_page():
        query, which, number = request.args.get("q", "").strip()[:80], request.args.get("show", ""), _page_number()
        which = which if which in rec.JOB_FILTERS else ""
        rows, total = rec.jobs_page(query, which, number)
        return show("jobs", rows=rows, total=total, page=number, pages=rec.pages(total), query=query, which=which,
                    filters=rec.JOB_FILTERS, state=rec.job_state, reasons=desk.REASONS)

    def _job_form(job):
        return show("job_form", job=job or {}, employers=rec.employer_choices(), statuses=rec.JOB_STATUSES,
                    job_types=data.JOB_TYPES, work_modes=data.WORK_MODES, levels=data.EXPERIENCE_LEVELS,
                    industries=data.INDUSTRIES, default_days=job_store.DEFAULT_DAYS,
                    max_questions=questions.MAX_QUESTIONS)

    @page("/jobs/new", "jobs.edit")
    def job_new():
        return _job_form(None)

    @page("/jobs/<int:job_id>", "jobs.edit")
    def job_edit(job_id):
        job = job_store.get_job(job_id)
        return _job_form(job) if job else _message("Not found", "This job no longer exists.", 404)

    @page("/applications", "applications.manage")
    def applications_page():
        stage, number = request.args.get("show", ""), _page_number()
        stage = stage if stage in rec.APPLICATION_STAGES else ""
        job_id, seeker_id = request.args.get("job", type=int), request.args.get("seeker", type=int)
        rows, total = rec.applications_page(stage, seeker_id, job_id, number)
        return show("applications", rows=rows, total=total, page=number, pages=rec.pages(total), which=stage,
                    stages=rec.APPLICATION_STAGES, job_id=job_id, seeker_id=seeker_id)

    @page("/prices", "prices.manage")
    def prices_page():
        return show("prices", rows=price_plans.plans(include_off=True, fresh=True), max_days=price_plans.MAX_DAYS)

    @page("/reviews", "reviews.manage")
    def reviews_page():
        which, number = request.args.get("show", reviews.WAITING), _page_number()
        rows, total = reviews.admin_page(which, number)
        return show("reviews", rows=rows, total=total, page=number, pages=rec.pages(total), which=which,
                    filters={**reviews.STATUSES, "": "All"}, ratings=reviews.RATINGS)

    @page("/services", "services.manage")
    def services_page():
        return show("services", rows=services.services(fresh=True), states=services.STATES,
                    launch=launch_check.rows(), launch_states=launch_check.STATES, by_hand=launch_check.BY_HAND)

    @page("/content", "content.manage")
    def content_page():
        return show("content", groups=site_content.GROUPS, changed=site_content.changed)

    @page("/content/<group>", "content.manage")
    def content_edit(group):
        if group not in site_content.GROUPS:
            return _message("Not found", "There is no such page.", 404)
        return show("content_form", group=group, spec=site_content.GROUPS[group], values=site_content.values(group),
                    changed=site_content.changed(group))

    # -------------------------------------------------------------- APIs --
    @api("/jobs/bulk")
    def api_jobs_bulk(form):
        """One decision for one or several job ads: approve, reject, review, suspend, or check (read, nothing to change)."""
        ids, action = form.get("ids"), v.text(form, "action")
        if not isinstance(ids, list) or not ids or not all(type(i) is int and 0 < i < 2 ** 63 for i in ids):
            raise rec.FormError("Choose at least one job.", "ids")
        if len(ids) > desk.MAX_BULK:
            raise rec.FormError(f"Choose at most {desk.MAX_BULK} jobs at once.", "ids")
        if action != "check" and action not in desk.ACTIONS:
            raise rec.FormError("Choose what to do with the jobs.", "action")
        done, failed, reason = [], [], v.clean_text(form.get("reason"), 300)
        _note(job_ids=done)                                 # filled below; also right when the database stops half way
        for job_id in dict.fromkeys(ids):
            job, problem = job_store.get_job(job_id), None
            if not job:
                problem = "It no longer exists."
            elif action == "check":
                desk.mark_checked(job)
            else:
                _status, problem = desk.moderate(job, action, reason)
            if problem:
                failed.append({"id": job_id, "error": problem})
            else:
                done.append(job_id)
        return {"done": done, "failed": failed}

    @api("/automation")
    def api_automation(form):
        """Switch one rule on or off; "all" pauses or starts everything."""
        rule, on = v.text(form, "rule"), form.get("on")
        if rule != "all" and rule not in auto.RULES or not isinstance(on, bool):
            raise rec.FormError("Choose what to switch on or off.", "rule")
        _note(rule=rule, on=on)
        auto.switch(rule, on)
        if on:
            auto.run_soon()
        name = "Automation" if rule == "all" else f"“{auto.RULES[rule][1]}”"
        return {"message": f"{name} is {'on' if on else 'paused' if rule == 'all' else 'off'}."}

    @api("/search")
    def api_search(form):
        query = v.clean_text(form.get("q"), 80)
        if not query:
            raise rec.FormError("Write what you are looking for.", "q")
        found = people.quick_search(query, lambda p: aa.has_permission(p, aa.current_admin()))
        _note(found=len(found))                             # not the words: they are often a name
        return {"found": found}

    @api("/export/<kind>")
    def api_export(form, kind):
        if kind not in people.FILES or not aa.has_permission(people.FILES[kind][0], aa.current_admin()):
            abort(403)
        text, rows = people.csv_file(kind)
        _note(rows=rows)
        return {"text": text, "name": f"JOBFLEX {kind} {au_time.day(datetime.now(timezone.utc))}.csv",
                "message": f"{rows} row{'' if rows == 1 else 's'} downloaded."}

    @api("/payments/<int:payment_id>/refund-decline")
    def api_refund_decline(form, payment_id):
        _note(payment_id=payment_id)
        return rec.decline_refund(payment_id) and {"message": "The request is closed. No money was moved."}

    @api("/reviews/<int:review_id>/status")
    def api_review_status(form, review_id):
        status = form.get("status")
        if status not in (reviews.PUBLISHED, reviews.HIDDEN):
            raise rec.FormError("Choose Publish or Hide.", "status")
        _note(review_status=status)
        return reviews.set_status(review_id, status) and {
            "message": "The review is online." if status == reviews.PUBLISHED else "The review is hidden."}

    @api("/reviews/<int:review_id>/reply")
    def api_review_reply(form, review_id):
        """Publish or hide the company's reply to a review."""
        status = form.get("status")
        if status not in (reviews.PUBLISHED, reviews.HIDDEN):
            raise rec.FormError("Choose Publish or Hide.", "status")
        _note(reply_status=status)
        return reviews.set_reply_status(review_id, status) and {
            "message": "The reply is online." if status == reviews.PUBLISHED else "The reply is hidden."}

    @api("/reviews/<int:review_id>/delete")
    def api_review_delete(form, review_id):
        return reviews.delete(review_id) and {"message": "Review deleted."}

    @api("/services")
    def api_service_create(form):
        service_id = services.create(form)
        _note(service_id=service_id)
        return {"message": "Service added.", "id": service_id}

    @api("/services/test-email")
    def api_test_email(form):
        """To the signed-in admin only, so it can't be used to write to strangers."""
        me = aa.current_admin()
        if security.too_often(("test-email", me["id"]), 3):
            raise services.ServiceError("Please wait a minute before you send another one.")
        problem = auth_common.send_email(me["email"], "JOBFLEX test email", "Hello,\n\nthis is the test email you asked for on the "
                                         "Services page. Emails from the JOBFLEX website work.")
        if problem:
            raise services.ServiceError(problem)
        return {"message": "Sent to your own email address. Look in your inbox, and in the spam folder."}

    @api("/services/<service_id>")
    def api_service_update(form, service_id):
        done = services.update(service_id, form)
        _note(due=str(form.get("due"))[:10])
        return done and {"message": "Service saved."}

    @api("/services/<service_id>/delete")
    def api_service_delete(form, service_id):
        return services.delete(service_id) and {"message": "Removed from the list."}

    @api("/jobs")
    def api_job_create(form):
        job_id = rec.save_job(form)
        desk.seen(job_store.get_job(job_id))                # an admin wrote it: automation leaves this text alone
        _note(job_id=job_id, job_status=form.get("status"))
        return {"message": "Job added.", "next": url_for("adminmanage.jobs_page"), "id": job_id}

    @api("/jobs/<int:job_id>")
    def api_job_update(form, job_id):
        before = job_store.get_job(job_id)
        auto.admin_decided(job_id)
        saved = rec.save_job(form, job_id)
        _note(job_status=str(form.get("status"))[:20])
        if saved:
            desk.seen(job_store.get_job(job_id))
        if saved and before["status"] != form.get("status") and form.get("status") in inbox.JOB_NEWS:
            inbox.job_moderated(before, form["status"])
        return saved and {"message": "Job saved.", "next": url_for("adminmanage.jobs_page")}

    @api("/applications")
    def api_application_create(form):
        application_id = rec.add_application(form)
        _note(application_id=application_id)
        return {"message": "Application added.", "id": application_id}

    @api("/applications/<int:application_id>/stage")
    def api_application_stage(form, application_id):
        before = rec.set_stage(application_id, form.get("stage"))
        _note(stage=str(form.get("stage"))[:20])
        job = before and job_store.get_job(before["job_id"])
        if job and before["stage"] != form.get("stage"):
            inbox.stage_changed(before, job, form["stage"])
        return before and {"message": "Stage saved."}

    @api("/prices")
    def api_price_create(form):
        price_id = price_plans.create(form)
        _note(price_id=price_id, price=str(form.get("price"))[:20])
        return {"message": "Price created.", "id": price_id}

    @api("/prices/<price_id>")
    def api_price_update(form, price_id):
        before = price_plans.get(price_id, include_off=True)
        done = price_plans.update(price_id, form)
        _note(old_price=before and before["price"], price=str(form.get("price"))[:20])
        return done and {"message": "Price saved."}

    @api("/prices/<price_id>/active")
    def api_price_active(form, price_id):
        on = form.get("active") in (True, "1")
        _note(active=on)
        return price_plans.set_active(price_id, on) and {"message": "Price is on sale." if on else "Price switched off."}

    @api("/prices/<price_id>/delete")
    def api_price_delete(form, price_id):
        return price_plans.delete(price_id) and {"message": "Price deleted."}

    @api("/content/<group>")
    def api_content_save(form, group):
        if group not in site_content.GROUPS:
            return None
        site_content.save(group, form)
        return {"message": "Saved. Visitors see it now."}

    @api("/content/<group>/reset")
    def api_content_reset(form, group):
        if group not in site_content.GROUPS:
            return None
        site_content.reset(group)
        return {"message": "The original texts are back."}

    return bp
