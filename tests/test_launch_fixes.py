"""Applicants hear about closed jobs, the database is down, salaries of A$0, easy passwords and throwaway mailboxes."""
from datetime import timedelta

import pytest

import auth_common
import inbox
import job_store
import seeker_store
import validators as v
from tests import fake_supabase as fs
from tests.control_helpers import admin, job, seeker  # noqa: F401
from tests.test_control_records import GOOD as ADMIN_JOB
from tests.test_job_form_rules import GOOD
from tests.test_questions_reviews_salary import client, employer, text  # noqa: F401


# ---------------------------------------------- applicants of a closed job --
def _news(fake_db, who):
    return [n["title"] for n in fake_db.rows["notifications"] if n.get("seeker_id") == who]


@pytest.fixture
def applied(fake_db):
    """(job, someone who waits for an answer, someone who was already turned down)"""
    jid = job(status="Approved")
    ada, bob = seeker(), seeker("bob@example.test", "Bob Test")
    for who in (ada, bob):
        assert seeker_store.add_application(who, jid)
    next(a for a in fake_db.rows["applications"] if a["seeker_id"] == bob)["status"] = "Rejected"
    return jid, ada, bob


@pytest.mark.parametrize("by", ["employer", "admin"])
def test_deleting_a_job_tells_the_people_who_wait(applied, admin, employer, fake_db, by):
    jid, ada, bob = applied
    if by == "employer":
        assert employer.post(f"/api/employer/jobs/{jid}/delete", json={"confirm": "DELETE"}).status_code == 200
    else:
        admin.post(f"/jobs/{jid}/delete", {"confirm": "DELETE"})
    assert _news(fake_db, ada) == ["Job removed: Baker"] and _news(fake_db, bob) == []
    assert "Job removed: Baker" in text(client(seeker_id=ada), "/seeker/notifications")


def test_closing_an_employer_account_tells_applicants(fake_db):
    import app as app_module
    boss = fake_db.table("employers").insert({"email": "boss@closing.test"}).execute().data[0]["id"]
    jid, ada = job(status="Approved", employer_id=boss), seeker()
    seeker_store.add_application(ada, jid)
    with app_module.app.app_context():
        assert job_store.delete_employer_account(boss)[0]
    assert _news(fake_db, ada) == ["Job removed: Baker"]


def test_a_job_that_ends_is_told_once(applied, fake_db):
    import app as app_module
    jid, ada, bob = applied
    now = job_store._now()
    job_store.update_job(jid, live_from=(now - timedelta(days=30)).isoformat(), live_until=(now - timedelta(hours=1)).isoformat())
    with app_module.app.app_context():
        inbox.job_end_notices()
        inbox.job_end_notices()
    assert _news(fake_db, ada) == ["Job closed: Baker"] and _news(fake_db, bob) == []


def test_a_failed_deletion_tells_nobody(applied, employer, fake_db, monkeypatch):
    jid, ada, _bob = applied
    real = fs._Query.execute

    def refuse(self):
        if self.op == "delete" and self.name == "jobs":
            raise ValueError("no")
        return real(self)
    monkeypatch.setattr(fs._Query, "execute", refuse)
    employer.post(f"/api/employer/jobs/{jid}/delete", json={"confirm": "DELETE"})
    assert _news(fake_db, ada) == []


# --------------------------------------------------------- database is down --
@pytest.fixture
def down(monkeypatch):
    """down(True) stops the database, down(False) starts it again."""
    real = fs._Query.execute
    monkeypatch.setattr(auth_common, "demo_enabled", lambda: False)     # demo mode shows sample jobs instead

    def switch(off):
        def refuse(self):
            raise ConnectionError("down")
        monkeypatch.setattr(fs._Query, "execute", refuse if off else real)
        job_store._cache["failed_at"] = -1e9
    yield switch
    monkeypatch.setattr(fs._Query, "execute", real)
    job_store.refresh()


def _forget_jobs():
    job_store.refresh()
    job_store._cache["jobs"] = None


def test_outage_says_try_again_and_recovers_at_once(down):
    jid = job(status="Approved")
    c = client()
    _forget_jobs()
    down(True)
    r = c.get(f"/jobs/{jid}")
    assert r.status_code == 503 and r.headers["Retry-After"] and "not available right now" in r.get_data(as_text=True)
    r = c.get(f"/api/jobs/{jid}")
    assert r.status_code == 503 and "try again" in r.get_json()["error"]
    down(False)
    assert "Baker" in text(c, f"/jobs/{jid}")
    text(c, "/jobs/999999", 404)                                    # a job that really does not exist


def test_visitors_keep_seeing_the_last_jobs(down, monkeypatch):
    jid = job(status="Approved")
    c = client()
    text(c, f"/jobs/{jid}")
    monkeypatch.setattr(job_store, "_CACHE_TTL", 0)
    down(True)
    assert "Baker" in text(c, f"/jobs/{jid}")
    job_store.refresh()                                             # something changed: the old copy may be wrong
    text(c, f"/jobs/{jid}", 503)


def test_an_outage_signs_nobody_out(down, employer):
    ada = client(seeker_id=seeker())
    down(True)
    for c, page in ((ada, "/dashboard/seeker"), (employer, "/dashboard/employer"), (ada, "/")):
        text(c, page, 503)
    down(False)
    text(ada, "/dashboard/seeker")
    text(employer, "/dashboard/employer")


def test_an_error_page_during_an_outage(down, employer, monkeypatch):
    import app as app_module
    monkeypatch.setitem(app_module.app.config, "PROPAGATE_EXCEPTIONS", False)       # as on the live site
    down(True)
    text(employer, "/no-such-page", 503)


# ------------------------------------------------------------------ salary --
@pytest.mark.parametrize("low, high", [(0, 0), (0, 50000), ("$0", "$0"), (0.4, 0.4)])
def test_a_salary_of_zero_is_refused(employer, admin, low, high):
    r = employer.post("/api/post-job", json={**GOOD, "salary_min": low, "salary_max": high})
    assert r.status_code == 400 and "above 0" in r.get_json()["error"]
    assert admin.post("/jobs", {**ADMIN_JOB, "salary_min": low, "salary_max": high}, 400)["field"] == "salary_min"


# ----------------------------------------------------- passwords and emails --
@pytest.mark.parametrize("easy", ["password1", "Password123!", "P@ssw0rd1", "123qwerty", "Welcome2026", "abc12345", "1q2w3e4r",
                                  "aaaaaaa1", "12345678a", "jobflex2026"])
def test_easy_passwords_are_refused(easy):
    assert "easy to guess" in v.validate_new_password(easy)


@pytest.mark.parametrize("good", ["NewPass123", "purple7tractor", "k7$9Qz2x", "MyDogSam2019", "passionfruit88"])
def test_other_passwords_are_accepted(good):
    assert v.validate_new_password(good) is None


def test_sign_up_refuses_throwaway_mailboxes_and_easy_passwords():
    c = client()
    body = {"full_name": "Eve Test", "email": "eve@eu.mailinator.com", "password": "password1"}
    r = c.post("/api/seeker/register", json=body)
    assert r.status_code in (400, 422) and set(r.get_json()["errors"]) == {"email", "password"}
    assert v.validate_new_email("eve@gmail.com") is None and v.validate_company_email("eve@yopmail.com")
    assert not v.is_company_email("eve@guerrillamail.com") and v.is_company_email("eve@acme.com.au")
