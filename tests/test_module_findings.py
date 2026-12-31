"""Company names, invoices, double clicks, skill matching, broken input, rejected ads and closing dates."""
import copy
from datetime import datetime, timedelta, timezone

import pytest

import admin_auth
import admin_crypto
import au_time
import db
import job_store
import matching
import seeker_store
from tests import fake_supabase as fs
from tests.control_helpers import admin, job, sale, seeker, stripe_on, webhook  # noqa: F401
from tests.test_job_form_rules import GOOD
from tests.test_questions_reviews_salary import client, employer, text  # noqa: F401


# ------------------------------------------------------ company names --
@pytest.mark.parametrize("other", ["Acmé Pty", "ACME-PTY", "Acme  Pty.", "AcmePty", "Ａcme Pty"])
def test_names_that_share_a_company_page_are_the_same_name(other):
    assert db.same_name("Acme Pty", other)


def test_different_names_stay_different():
    assert not db.same_name("Acme Pty", "Acme Group") and not db.same_name("東京", "大阪")
    assert db.same_name("Straße", "Strasse")


# ----------------------------------------------------------- invoices --
def _paid(fake_db, count=1, days=45):
    ids = [job(title=f"Baker {i}") for i in range(count)]
    session = sale(ids[0], days=days)
    if count > 1:
        session["metadata"].update(kind="job_bulk", job_ids=",".join(map(str, ids)))
        session["amount_total"] = 2900 * count
    assert webhook("checkout.session.completed", session).status_code == 200
    return [o["id"] for o in fake_db.rows["job_orders"] if o["job_id"] in ids]


def _refund(cents, total):
    webhook("charge.refunded", {"payment_intent": "pi_cs_1", "amount": total, "amount_refunded": cents})


def test_invoice_shows_the_days_that_were_bought_and_a_refund(stripe_on, fake_db, employer):
    [order] = _paid(fake_db)
    page = text(employer, f"/employer/billing/{order}")
    assert "Job listing, 45 days" in page and "Status: Paid" in page and "Refunded" not in page
    before = text(employer, "/employer/billing")
    _refund(2900, 2900)
    page = text(employer, f"/employer/billing/{order}")
    assert "Status: Refunded" in page and "Status: Paid" not in page and "A$29.00" in page
    after = text(employer, "/employer/billing")
    assert "After A$29.00 in refunds" in after and "refunds" not in before


def test_part_refund_of_a_payment_for_several_jobs(stripe_on, fake_db, employer):
    orders = _paid(fake_db, 2)
    _refund(1000, 5800)
    for order in orders:
        page = text(employer, f"/employer/billing/{order}")
        assert "Status: Partly refunded" in page and "of the A$58.00 payment" in page
    assert "After A$10.00 in refunds" in text(employer, "/employer/billing")      # counted once, not per job


def test_a_paid_job_is_published_before_migration_013(stripe_on, fake_db, employer):
    fake_db.missing_columns = {("job_orders", "payment_session"), ("job_orders", "days")}
    try:
        [order] = _paid(fake_db)
        assert "Status: Paid" in text(employer, f"/employer/billing/{order}")
    finally:
        fake_db.missing_columns = set()


# ------------------------------------------------------ double clicks --
def test_double_click_on_apply_and_save(monkeypatch, fake_db):
    who = seeker()
    jid = job(status="Approved")
    c = client(seeker_id=who)
    assert c.post(f"/api/jobs/{jid}/apply").status_code == 201 and c.post(f"/api/jobs/{jid}/save").get_json()["saved"]
    real = fs._Query.execute

    def not_there_yet(self):            # the second click looks before the first one is written
        out = real(self)
        if self.op == "select" and self.name in ("applications", "saved_jobs"):
            out.data = []
        return out
    monkeypatch.setattr(fs._Query, "execute", not_there_yet)
    again, saved = c.post(f"/api/jobs/{jid}/apply"), c.post(f"/api/jobs/{jid}/save")
    assert again.status_code == 200 and again.get_json()["already_applied"]
    assert saved.status_code == 200 and saved.get_json()["saved"]
    monkeypatch.undo()
    assert len(seeker_store.get_applications(who)) == 1


# ----------------------------------------------------------- matching --
def _matched(tag, words, skills=()):
    ad = {"title": "Role", "tags": [tag], "mode": "On-site", "type": "Full-time", "location": "Sydney"}
    return matching.score_job(ad, {"headline": words, "skills": list(skills), "interests": []})[1] == [tag]


@pytest.mark.parametrize("tag, words", [("Java", "JavaScript developer"), ("Go", "A good team player"), ("R", "Team leader"),
                                        ("C", "Customer care"), ("C", "C++ and C# work"), ("R", "R&D engineer")])
def test_part_of_a_word_is_not_a_skill(tag, words):
    assert not _matched(tag, words)


@pytest.mark.parametrize("tag, words", [("Java", "Java, Spring."), ("Node.js", "Built with node js"), ("NodeJS", "Node.js"),
                                        ("Full-stack", "full stack work"), ("CI/CD", "CI/CD pipelines"), ("C++", "C++/Qt"),
                                        ("REST API", "Designed REST APIs"), ("R", "Statistics in R"), ("AWS", "AWS")])
def test_whole_words_are_found_however_they_are_written(tag, words):
    assert _matched(tag, words)


def test_a_skill_from_the_profile_matches():
    assert _matched("REST APIs", "", ["REST API"]) and not _matched("Java", "", ["JavaScript"])


# ------------------------------------------------------- broken input --
def test_enormous_salary_is_refused(employer):
    for huge in (10 ** 400, "9" * 400):
        r = employer.post("/api/post-job", json={**GOOD, "salary_max": huge})
        assert r.status_code == 400 and "Salary Max" in r.get_json()["error"]


def test_admin_addresses_refuse_the_wrong_kind_of_input(admin):
    jid = job(status="Approved")
    for bad in (["reject"], {"a": 1}, 5, None):
        admin.post(f"/jobs/{jid}/moderate", {"action": bad}, 400)
    for bad in (["a@b.c"], {"a": 1}, 5):
        with pytest.raises(admin_auth.AdminError):
            admin_auth.normalise_email(bad)
        assert isinstance(admin_crypto.normalise_code(bad), str)


# ------------------------------------------------------ rejected ads --
def _reject(admin, **fields):
    now = job_store._now()
    jid = job(**{"status": "Approved", "live_from": now.isoformat(), "live_until": (now + timedelta(days=30)).isoformat(),
                 "package": "standard", **fields})
    admin.post(f"/jobs/{jid}/moderate", {"action": "reject", "reason": "No duties"})
    return jid


def test_rejected_paid_ad_is_corrected_and_approved_without_paying_again(admin, employer):
    jid = _reject(admin)
    end = job_store.get_job(jid)["live_until"]
    assert "Correct and send again" in text(employer, "/dashboard/employer")
    page = text(employer, f"/post-job?job={jid}")
    assert "data-paid=" in page and "already paid" in page and "charged per job" not in page
    r = employer.put(f"/api/employer/jobs/{jid}", json={**GOOD, "title": "Better title"})
    assert r.get_json()["status"] == "Pending"
    ad = job_store.get_job(jid)
    assert (ad["title"], ad["status"], ad["live_until"]) == ("Better title", "Pending", end)
    assert text(client(), f"/jobs/{jid}", 404)                              # only the admin can put it online
    assert employer.put(f"/api/employer/jobs/{jid}", json=GOOD).status_code == 404
    admin.post(f"/jobs/{jid}/moderate", {"action": "approve"})
    assert job_store.get_job(jid)["status"] == "Approved" and job_store.get_job(jid)["live_until"] > end        # the wait is given back


def test_rejected_ad_that_was_never_paid_for_becomes_a_draft(admin, employer):
    jid = _reject(admin, status="Draft", live_from=None, live_until=None)
    assert "data-paid=" not in text(employer, f"/post-job?job={jid}")
    assert employer.put(f"/api/employer/jobs/{jid}", json=GOOD).get_json()["status"] == "Draft"
    admin.post(f"/jobs/{jid}/moderate", {"action": "approve"}, 409)


def test_other_ads_cannot_be_changed(admin, employer):
    jid = _reject(admin)
    assert client(employer_id=2).put(f"/api/employer/jobs/{jid}", json=GOOD).status_code in (302, 401, 403, 404)
    for status in ("Suspended", "Review", "Pending"):       # a live ad: test_handover_fixes.py
        assert employer.put(f"/api/employer/jobs/{job(status=status)}", json=GOOD).status_code == 404


def test_old_closing_date_does_not_block_sending_again(admin, employer):
    jid = _reject(admin, closing_date="2026-01-01")
    assert "2026-01-01" not in text(employer, f"/post-job?job={jid}")


# ------------------------------------------------------ closing dates --
@pytest.mark.parametrize("now, online", [("2027-01-10T12:30:00", True), ("2027-01-10T14:30:00", False)])
def test_ad_ends_at_midnight_in_sydney(monkeypatch, now, online):
    now = datetime.fromisoformat(now).replace(tzinfo=timezone.utc)      # late on the 10th, early on the 11th in Sydney
    monkeypatch.setattr(job_store, "_now", lambda: now)
    ad = job_store._shape({"id": 1, "status": "Approved", "closing_date": "2027-01-10",
                           "created_at": "2027-01-01T00:00:00+00:00"}, {})
    assert job_store.is_live(ad) is online
    assert job_store.last_day(ad).isoformat() == "2027-01-10" and au_time.label(ad["ends_at"]) == "10 Jan 2027"


# ---------------------------------------------------- shared job list --
def test_pages_never_change_the_shared_jobs(admin, employer):
    who = seeker()
    job(status="Approved", skills=[])
    job_store.refresh()
    job_store.all_jobs()
    before = copy.deepcopy(job_store._cache["jobs"])
    s = client(seeker_id=who)
    for c, paths in ((client(), ("/", "/jobs", "/companies", "/salary-guide", "/sitemap.xml", "/api/jobs")),
                     (s, ("/dashboard/seeker", "/seeker/matches", "/seeker/alerts", "/seeker/resume")),
                     (employer, ("/dashboard/employer", "/applicants", "/cart", "/employer/billing"))):
        for path in paths:
            assert c.get(path).status_code == 200, path
    assert job_store._cache["jobs"] == before
    mine = job_store.get_job(before[0]["id"])
    mine["title"] = "changed"
    mine["tags"].append("changed")
    assert job_store._cache["jobs"] == before
