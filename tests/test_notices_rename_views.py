"""Notices about applications, renaming a company, and counting each visitor of a job once."""
import pytest

import job_store
import seeker_store
from tests.control_helpers import admin, job, seeker  # noqa: F401
from tests.test_questions_reviews_salary import client, employer, text  # noqa: F401


def _news(fake_db, role, who):
    return [n["title"] for n in fake_db.rows["notifications"] if n.get(f"{role}_id") == who]


@pytest.fixture
def applied(fake_db):
    """(job, seeker, application)"""
    jid, ada = job(status="Approved"), seeker()
    assert client(seeker_id=ada).post(f"/api/jobs/{jid}/apply").status_code == 201
    return jid, ada, seeker_store.get_applications(ada)[0]["id"]


# ----------------------------------------------------------------- notices --
def test_admin_stage_change_tells_the_applicant_once(applied, admin, fake_db):
    _jid, ada, application = applied
    admin.post(f"/applications/{application}/stage", {"stage": "Shortlisted"})
    admin.post(f"/applications/{application}/stage", {"stage": "Shortlisted"})
    assert _news(fake_db, "seeker", ada) == ["You've been shortlisted: Baker"]
    admin.post("/applications/99999/stage", {"stage": "Shortlisted"}, 404)


@pytest.mark.parametrize("by", ["admin", "employer"])
def test_deleting_an_application_tells_the_applicant(applied, admin, employer, fake_db, by):
    _jid, ada, application = applied
    if by == "admin":
        admin.post(f"/applications/{application}/delete", {"confirm": "DELETE"})
    else:
        assert employer.post(f"/api/employer/applications/{application}/delete", json={"confirm": "DELETE"}).status_code == 200
    assert _news(fake_db, "seeker", ada) == ["Application removed: Baker"]


def test_someone_who_was_turned_down_is_not_told_again(applied, admin, fake_db):
    _jid, ada, application = applied
    admin.post(f"/applications/{application}/stage", {"stage": "Rejected"})
    assert _news(fake_db, "seeker", ada) == ["Update on your application: Baker"]
    admin.post(f"/applications/{application}/delete", {"confirm": "DELETE"})
    assert _news(fake_db, "seeker", ada) == []          # news about an application goes away with it


def test_withdrawing_tells_the_employer(applied, employer, fake_db):
    _jid, ada, application = applied
    before = len(_news(fake_db, "employer", 1))
    assert client(seeker_id=ada).post(f"/api/seeker/applications/{application}/remove").status_code == 200
    assert _news(fake_db, "employer", 1)[before:] == ["An applicant withdrew: Baker"]       # "new applicant" is still unread
    assert "An applicant withdrew" in text(employer, "/employer/notifications")


# --------------------------------------------------------- renamed company --
@pytest.fixture
def company(fake_db):
    """An employer called Old Name Pty, with a function that saves the company page under a name."""
    boss = fake_db.table("employers").insert({"email": "boss@renamed.test", "onboarding_complete": True}).execute().data[0]["id"]
    c = client(employer_id=boss)
    form = {"csrf_token": "csrf-test", "country": "AU", "registered_name": "Old Name Pty Ltd", "is_registered": "no",
            "contact_first": "Bo", "contact_last": "Boss", "phone_country": "AU", "phone": "0412345678"}

    def save(name):
        r = c.post("/employer/setup", data={**form, "company_name": name})
        assert r.status_code == 302, r.get_data(as_text=True)[-800:]
    save("Old Name Pty")
    save.id, save.client = boss, c
    return save


def _review(fake_db, who, key, name):
    return fake_db.table("company_reviews").insert({"seeker_id": who, "company_key": key, "company": name, "rating": 2, "title": "Slow",
                                                    "body": "x" * 40, "status": "Published"}).execute().data[0]["id"]


def test_new_name_shows_on_live_ads_with_the_reviews(company, fake_db):
    mine, custom = (job(status="Approved", employer_id=company.id, company=c) for c in ("Old Name Pty", "Agency Client"))
    others = job(status="Approved", company="Bread Pty")
    ada = seeker()
    review = _review(fake_db, ada, "old-name-pty", "Old Name Pty")
    company("Bright Name")
    names = {i: job_store.get_job(i)["company"] for i in (mine, custom, others)}
    assert names == {mine: "Bright Name", custom: "Agency Client", others: "Bread Pty"}
    page = text(client(), f"/jobs/{mine}")
    assert "Bright Name" in page and "Old Name Pty" not in page
    assert "Slow" in text(client(), "/companies/bright-name")                   # a new name does not hide bad reviews
    text(client(), "/companies/old-name-pty", 404)
    row = next(r for r in fake_db.rows["company_reviews"] if r["id"] == review)
    assert (row["company_key"], row["company"]) == ("bright-name", "Bright Name")


def test_rename_survives_a_person_who_reviewed_both_names(company, fake_db):
    ada = seeker()
    job(status="Approved", employer_id=company.id, company="Old Name Pty")
    for key in ("old-name-pty", "bright-name"):
        _review(fake_db, ada, key, key)
    company("Bright Name")
    assert "Bright Name" in text(client(), "/companies/bright-name")


def test_reviews_stay_while_someone_else_uses_the_old_name(company, fake_db):
    job(status="Approved", employer_id=None, company="Old Name Pty")
    review = _review(fake_db, seeker(), "old-name-pty", "Old Name Pty")
    company("Bright Name")
    assert next(r for r in fake_db.rows["company_reviews"] if r["id"] == review)["company_key"] == "old-name-pty"


# ------------------------------------------------------------------- views --
def test_each_visitor_counts_once(fake_db):
    jid, other = job(status="Approved"), job(status="Approved")
    views = lambda i: next(j for j in fake_db.rows["jobs"] if j["id"] == i)["views"]      # noqa: E731
    first, second = client(), client()
    for _ in range(5):
        text(first, f"/jobs/{jid}")
    assert views(jid) == 1
    text(second, f"/jobs/{jid}")
    text(first, f"/jobs/{other}")
    assert (views(jid), views(other)) == (2, 1)
