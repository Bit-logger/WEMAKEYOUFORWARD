"""An employer asks for a refund, Stripe reports one: the request, the email, and the job that goes offline."""
from datetime import timedelta

import pytest

import app as app_module
import auth_common
import job_store
from tests.control_helpers import admin, job, sale, stripe_on, webhook  # noqa: F401
from tests.test_questions_reviews_salary import client, employer, text  # noqa: F401


@pytest.fixture
def mails(monkeypatch, fake_db):
    """The emails that would go out: [(to, subject, body)]."""
    sent = []
    monkeypatch.setattr(auth_common, "in_background", lambda work, *args: work is auth_common.email_with_retry and sent.append(args))
    fake_db.table("employers").update({"is_demo": False}).eq("id", 1).execute()
    return sent


def buy(fake_db, sid="cs_1", jobs=1, days=30, job_id=None, ago=0):
    """A paid order. Returns (ids of the jobs, id of the first invoice)."""
    ids = [job_id] if job_id else [job(title=f"Baker {n}") for n in range(jobs)]
    session = sale(ids[0], sid=sid, days=days)
    if len(ids) > 1:
        session["metadata"].update(kind="job_bulk", job_ids=",".join(map(str, ids)))
        session["amount_total"] = 2900 * len(ids)
    assert webhook("checkout.session.completed", session).status_code == 200
    lines = [o for o in fake_db.rows["job_orders"] if o["payment_session"] == sid]
    if ago:
        for o in lines:
            o["created_at"] = (job_store._now() - timedelta(days=ago)).isoformat()
    return ids, lines[0]["id"]


def refund(cents, total=2900, sid="cs_1"):
    r = webhook("charge.refunded", {"payment_intent": f"pi_{sid}", "amount": total, "amount_refunded": cents})
    job_store.refresh()
    return r.status_code


def ask(c, order, reason="Posted twice by mistake", csrf="csrf-test"):
    return c.post(f"/employer/billing/{order}/refund", data={"csrf_token": csrf, "reason": reason})


def public(job_id):
    return app_module.app.test_client().get(f"/jobs/{job_id}").status_code


# ------------------------------------------------------------ the request --
def test_ask_for_a_refund(stripe_on, fake_db, employer, admin, mails):
    _, order = buy(fake_db)
    assert "Request a refund" in text(employer, "/employer/billing") and "A$29.00" in text(employer, f"/employer/billing/{order}/refund")
    assert ask(employer, order).status_code == 302
    (to, subject, body), = mails
    assert to == "info@jobflex.com.au" and f"JF-{order:06d}" in subject
    assert "Posted twice by mistake" in body and "A$29.00" in body and "pi_cs_1" in body
    assert "Posted twice" not in str(fake_db.rows["payments"])                     # stored encrypted
    page = text(employer, "/employer/billing")
    assert "Refund requested" in page and "Request a refund" not in page
    assert "relative overflow-x-auto" in page          # else its hidden texts make the page wider than a phone
    html = admin.page("/payments?show=asked")
    assert "Posted twice by mistake" in html and "0 hours after paying" in html and "1 refund request waits" in html
    ask(employer, order, "Again")                                                  # a second click asks nothing new
    assert len(mails) == 1 and "Again" not in admin.page("/payments")


@pytest.mark.parametrize("reason, message", [("  ", "Tell us why"), ("x" * 1001, "at most 1000")])
def test_a_reason_is_needed(stripe_on, fake_db, employer, mails, reason, message):
    _, order = buy(fake_db)
    r = ask(employer, order, reason)
    assert r.status_code == 422 and message in r.get_data(as_text=True)
    assert not mails and fake_db.rows["payments"][-1]["refund_requested_at"] is None


def test_the_reason_is_shown_as_text(stripe_on, fake_db, employer, admin, mails):
    _, order = buy(fake_db)
    ask(employer, order, "<script>alert(1)</script>")
    assert "<script>alert(1)" not in admin.page("/payments")


def test_nobody_else_can_ask_and_the_form_is_protected(stripe_on, fake_db, employer, mails):
    _, order = buy(fake_db)
    row = {k: v for k, v in fake_db.rows["employers"][0].items() if k not in ("id", "auth_user_id")}
    other = fake_db.table("employers").insert({**row, "email": "bob@other.test", "onboarding_complete": True}).execute().data[0]["id"]
    bob = client(employer_id=other)
    assert bob.get(f"/employer/billing/{order}/refund").status_code == 404 and ask(bob, order).status_code == 404
    assert app_module.app.test_client().get(f"/employer/billing/{order}/refund").status_code == 302
    ask(employer, order, csrf="wrong")
    assert not mails and fake_db.rows["payments"][-1]["refund_requested_at"] is None


def test_the_admin_closes_a_request_without_a_refund(stripe_on, fake_db, employer, admin, mails):
    ids, order = buy(fake_db)
    payment = fake_db.rows["payments"][-1]["id"]
    admin.post(f"/payments/{payment}/refund-decline", status=404)                  # nobody asked
    ask(employer, order)
    admin.post(f"/payments/{payment}/refund-decline")
    admin.post(f"/payments/{payment}/refund-decline", status=404)
    assert "Posted twice" not in admin.page("/payments") and "Refund not approved" in text(employer, "/employer/billing")
    assert public(ids[0]) == 200 and fake_db.rows["payments"][-1]["status"] == "paid"
    ask(employer, order)
    assert len(mails) == 1
    refund(2900)                                                                    # changed their mind: Stripe counts
    assert "Refunded" in text(employer, "/employer/billing") and "Refund not approved" not in text(employer, "/employer/billing")


def test_before_migration_017_the_link_is_not_shown(stripe_on, fake_db, employer, admin, mails):
    fake_db.missing_columns = {("payments", c) for c in ("refund_requested_at", "refund_reason", "refund_declined_at")}
    ids, order = buy(fake_db)
    assert "Request a refund" not in text(employer, "/employer/billing") and ask(employer, order).status_code == 302
    assert "Baker" in admin.page("/payments") and "migration_017" in admin.page("/payments?show=asked")
    assert not mails and refund(2900) == 200 and public(ids[0]) != 200


# ------------------------------------------------- after the refund in Stripe --
def test_a_full_refund_takes_the_job_offline_and_tells_the_employer_once(stripe_on, fake_db, employer, admin, mails):
    [jid], order = buy(fake_db)
    assert public(jid) == 200
    ask(employer, order)
    mails.clear()
    assert refund(2900) == 200
    ad = job_store.get_job(jid)
    assert public(jid) != 200 and ad["status"] == "Closed" and not ad["can_reopen"] and job_store.can_pay(ad)
    (to, subject, body), = mails
    assert to == fake_db.rows["employers"][0]["email"] and subject == "Your refund of A$29.00 has been made"
    assert "offline" in body and "5 to 10 business days" in body
    assert "refund request" not in admin.page("/payments")                         # answered by the refund
    job_store.set_status(ad, "Approved")                                            # an admin gives the job back
    assert refund(2900) == 200                                                      # Stripe repeats its message
    assert public(jid) == 200 and len(mails) == 1


def test_a_part_refund_leaves_the_job_online(stripe_on, fake_db, mails):
    [jid], _ = buy(fake_db)
    refund(1000)
    assert public(jid) == 200 and "A$10.00" in mails[0][1] and "offline" not in mails[0][2]
    refund(2900)                                                                    # the rest
    assert public(jid) != 200 and "A$19.00" in mails[1][1]


def test_all_jobs_of_one_payment_go_offline(stripe_on, fake_db, mails):
    ids, _ = buy(fake_db, jobs=3)
    refund(8700, 8700)
    assert all(public(i) != 200 for i in ids) and "The 3 jobs are offline" in mails[0][2]


def _renewed(fake_db):
    """Bought 25 days ago for 30 days, and 30 more days today: 35 days left."""
    [jid], _ = buy(fake_db, ago=25)
    fake_db.table("jobs").update({"live_until": (job_store._now() + timedelta(days=5)).isoformat()}).eq("id", jid).execute()
    job_store.refresh()
    buy(fake_db, "cs_2", job_id=jid)
    job_store.refresh()
    assert job_store.get_job(jid)["days_left"] == 35
    return jid


@pytest.mark.parametrize("sid, left", [("cs_2", 5), ("cs_1", 30)])
def test_time_from_another_payment_stays(stripe_on, fake_db, mails, sid, left):
    jid = _renewed(fake_db)
    refund(2900, sid=sid)
    assert job_store.get_job(jid)["days_left"] == left and public(jid) == 200 and "offline" not in mails[0][2]
    refund(2900, sid="cs_1" if sid == "cs_2" else "cs_2")
    assert public(jid) != 200


def test_a_refunded_job_can_be_paid_again(stripe_on, fake_db, mails):
    [jid], _ = buy(fake_db)
    refund(2900)
    buy(fake_db, "cs_2", job_id=jid)
    job_store.refresh()
    assert public(jid) == 200 and job_store.get_job(jid)["days_left"] == 30


def test_a_suspended_job_stays_suspended(stripe_on, fake_db, mails):
    [jid], _ = buy(fake_db)
    job_store.set_status(job_store.get_job(jid), "Suspended")
    refund(2900)
    assert job_store.get_job(jid)["status"] == "Suspended"


def test_if_the_job_cannot_be_changed_stripe_tries_again(stripe_on, fake_db, mails, monkeypatch):
    [jid], _ = buy(fake_db)
    with monkeypatch.context() as broken:
        broken.setattr(job_store, "update_job", lambda *a, **k: 1 / 0)
        assert refund(2900) == 500
    assert not mails and fake_db.rows["payments"][-1]["status"] == "paid"
    assert refund(2900) == 200 and public(jid) != 200 and len(mails) == 1


def test_a_deleted_job_or_account_does_not_stop_the_refund(stripe_on, fake_db, mails):
    [jid], _ = buy(fake_db)
    fake_db.table("jobs").delete().eq("id", jid).execute()
    fake_db.table("employers").delete().eq("id", 1).execute()
    assert refund(2900) == 200 and fake_db.rows["payments"][-1]["status"] == "refunded" and not mails
