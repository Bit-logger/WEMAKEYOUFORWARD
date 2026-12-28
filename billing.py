"""The employer's payments, with a printable invoice for each paid job (made from job_orders)."""
from decimal import ROUND_HALF_UP, Decimal

from flask import Blueprint, abort, render_template

import data
import job_store
from db import get_db
from employer_auth import current_company, current_employer, employer_required

bp = Blueprint("billing", __name__)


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


def gst_in(amount):
    """The GST inside a price that includes it: one eleventh."""
    return float((Decimal(str(amount)) / 11).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _invoice(order, payments):
    payment = payments.get(order.get("payment_session")) or {}
    job = job_store.get_job(order["job_id"]) if order.get("job_id") else None
    return {"id": order["id"], "number": f"JF-{order['id']:06d}", "amount": float(order.get("amount") or 0),
            "gst": gst_in(order.get("amount") or 0),
            "date": str(order.get("created_at") or "")[:10], "job": job["title"] if job else "Deleted job",
            "job_id": job["id"] if job else None, "days": order.get("days"),
            "status": {"refunded": "Refunded", "part_refunded": "Partly refunded"}.get(payment.get("status"), "Paid"),
            # One payment can cover several jobs, and Stripe reports a refund for the payment as a whole.
            "refunded": _refunded(payment), "payment_amount": float(payment.get("amount") or 0)}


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
