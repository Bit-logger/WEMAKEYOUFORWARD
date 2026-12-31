"""The employer's payments, with a printable invoice for each paid job (made from job_orders), and asking for a refund.

A request moves no money: an admin decides, and makes the refund in Stripe (payments.record_refund notes it)."""
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import au_time
import auth_common
import data
import encryption
import job_store
import site_content
from db import get_db
from employer_auth import current_company, current_employer, employer_required

bp = Blueprint("billing", __name__)
MAX_REASON = 1000


def _orders(employer_id):
    return job_store._all_rows(lambda: get_db().table("job_orders").select("*").eq("employer_id", employer_id)
                               .order("id", desc=True))


def _payments(orders):
    """{Stripe session: payment} behind these orders. Orders from before migration_013 do not name their payment."""
    sessions = sorted({o["payment_session"] for o in orders if o.get("payment_session")})
    found = {}
    for i in range(0, len(sessions), 100):                      # the ids are part of the request's address
        rows = get_db().table("payments").select("*").in_("stripe_session_id", sessions[i:i + 100]).execute().data
        found.update({r["stripe_session_id"]: r for r in rows or []})
    return found


def _refunded(payment):
    return float(payment.get("refunded_amount") or 0)


def _refund_request(payment):
    """"open": the employer can ask for a refund, "asked", "declined", or None: nothing to ask or to show."""
    if payment.get("status") != "paid" or "refund_requested_at" not in payment:     # the column: migration_017
        return None
    if payment.get("refund_declined_at"):
        return "declined"
    return "asked" if payment["refund_requested_at"] else "open"


def gst_in(amount):
    """The GST inside a price that includes it: one eleventh."""
    return float((Decimal(str(amount)) / 11).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _invoice(order, payments):
    payment = payments.get(order.get("payment_session")) or {}
    job = job_store.get_job(order["job_id"]) if order.get("job_id") else None
    return {"id": order["id"], "number": f"JF-{order['id']:06d}", "amount": float(order.get("amount") or 0),
            "gst": gst_in(order.get("amount") or 0),
            "date": au_time.day(order.get("created_at")), "job": job["title"] if job else order.get("job_title") or "Deleted job",
            "job_id": job["id"] if job else None, "days": order.get("days"),
            "status": {"refunded": "Refunded", "part_refunded": "Partly refunded"}.get(payment.get("status"), "Paid"),
            # One payment can cover several jobs: "refunded" is about the payment, "back" is the part of this job (migration_018).
            "refunded": _refunded(payment), "back": float(order.get("refunded_amount") or 0), "payment_amount": float(payment.get("amount") or 0),
            "refund_request": _refund_request(payment)}


@bp.get("/employer/billing")
@employer_required
def overview():
    orders = _orders(current_employer()["id"])
    payments = _payments(orders)
    invoices = [_invoice(o, payments) for o in orders]
    refunded = sum(map(_refunded, payments.values()))
    drafts = [j for j in job_store.jobs_for_employer(current_employer()) if job_store.can_pay(j)]
    return render_template("account/billing.html", invoices=invoices, total=sum(i["amount"] for i in invoices) - refunded, refunded=refunded,
                           unpaid=drafts, currency=data.JOB_POST_CURRENCY)


@bp.get("/employer/billing/<int:order_id>")
@employer_required
def invoice(order_id):
    order = next((o for o in _orders(current_employer()["id"]) if o["id"] == order_id), None)
    if not order:
        abort(404)
    return render_template("account/invoice.html", invoice=_invoice(order, _payments([order])), company=current_company(),
                           currency=data.JOB_POST_CURRENCY)


@bp.route("/employer/billing/<int:order_id>/refund", methods=["GET", "POST"])
@employer_required
def refund(order_id):
    me = current_employer()
    order = next((o for o in _orders(me["id"]) if o["id"] == order_id), None)
    if not order:
        abort(404)
    payment = _payments([order]).get(order.get("payment_session")) or {}
    invoice = _invoice(order, {order.get("payment_session"): payment})
    if invoice["refund_request"] != "open":
        flash("You have already asked for this refund." if invoice["refund_request"] == "asked" else
              "You can't ask for a refund of this payment here. Write to us if you need help.", "info")
        return redirect(url_for("billing.overview"))
    reason, error = "", None
    if request.method == "POST":
        if auth_common.csrf_failed():
            return auth_common.csrf_bounce("billing.overview")
        reason = request.form.get("reason", "").replace("\r\n", "\n").strip()
        if not reason:
            error = "Tell us why you want a refund."
        elif len(reason) > MAX_REASON:
            error = f"Please use at most {MAX_REASON} characters."
        else:
            if _save_request(payment, reason):             # not twice after a double click
                _tell_support(me, invoice, payment, reason)
            flash("We got your refund request. We will answer by email.", "success")
            return redirect(url_for("billing.overview"))
    return render_template("account/refund.html", invoice=invoice, reason=reason, error=error, max_reason=MAX_REASON), \
        422 if error else 200


def _save_request(payment, reason):
    values = encryption.encrypt_row("payments", {"refund_requested_at": datetime.now(timezone.utc).isoformat(),
                                                 "refund_reason": reason})
    return bool(get_db().table("payments").update(values).eq("id", payment["id"]).eq("status", "paid")
                .is_("refund_requested_at", "null").execute().data)


def _tell_support(me, invoice, payment, reason):
    auth_common.in_background(
        auth_common.email_with_retry, site_content.values("contact")["support_email"],
        f"Refund request for invoice {invoice['number']}",
        f"Hello,\n\n{(current_company() or {}).get('name') or 'An employer'} ({me['email']}) asks for a refund.\n\n"
        f"Invoice: {invoice['number']}\nPaid: A${invoice['payment_amount']:.2f} for {payment.get('description') or invoice['job']}\n"
        f"Stripe number: {payment.get('payment_intent') or payment['stripe_session_id']}\n\nReason:\n{reason}\n\n"
        "To give the money back, open this payment in Stripe and choose Refund. The website does the rest. If you don't, "
        "answer the employer by email and close the request on the Payments page of the admin.")
